# -*- coding: utf-8 -*-
"""
工具结果持久化器 - 借鉴 Claude Code 的入口管控策略

核心职责:
  1. 单结果 > single_threshold (默认 50,000) 字符 -> 持久化到磁盘
  2. 消息级预算 > total_threshold (默认 200,000) 字符 -> 按大小排序持久化最大的几个
  3. 替换 content 为 <persisted-output> 块 + 2000 字节预览 + 文件路径
  4. 替换决策冻结 (预览字符串必须稳定 -> 保护 Prompt Cache)

设计原则:
  - 在 ToolResources 之后、消息拼接之前执行 ("入口管控")
  - 完全无 LLM API 调用 (磁盘写入是最低代价防线)
  - 失败回退: 持久化失败时保留原 content (不阻塞工具链)
  - 持久化时自动格式化 JSON 内容 (防止单行 JSON 导致 LLM 无法读取的死循环)

参考:
  - Claude Code src/constants/toolLimits.ts
  - Claude Code 5 层上下文结构
"""

import hashlib
import json as stdjson
import math
import re
import time
from collections import deque
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Dict, List, Tuple

import orjson
from loguru import logger

from ..dependencies import base_paths

# ============================================================
# 阈值常量 (与 Claude Code 对齐)
# ============================================================
SINGLE_RESULT_THRESHOLD = 50_000  # 单结果 > 50K 字符 -> 持久化
MESSAGE_TOTAL_THRESHOLD = 200_000  # 单条消息合计 > 200K -> 按大小截断
PREVIEW_BYTES = 2_000  # 预览字节数
# 只检查首个非空白字符或标记，避免为大段日志生成去掉首尾空白的副本。
_JSON_PREFIX = re.compile(r"\s*+[\[{]")
_PERSISTED_PREFIX = re.compile(r"\s*+<persisted-output>\r?\n")
_PERSISTED_FOOTER = "The full content was truncated due to size limits. Use the file path above to read it if needed."
# meta.json 里 arguments 的单项字符串上限：write/edit 的正文可能有数百 KB，
# 元信息只需可追溯，不需要全文（全文本来就在 .txt 结果文件里）。
_META_ARGS_MAX_CHARS = 200
# 绝对上限：任意结果超过此值无条件落盘（不看 success / SKIP_TOOLS / 失败文案）。
# 兜底原因：is_command_failure 是 bash 格式白名单，非 bash 失败结果（powershell
# 「退出码 1」等）不被识别，叠上「失败结果直接跳过」后会原样顶进历史。
_HARD_PERSIST_LIMIT = 200_000
# 失败兜底：失败结果超此值即落盘（覆盖 50K~200K 的失败漏网结果，如 168,583）。
_FAILURE_PERSIST_LIMIT = 50_000
# 四个阈值语义（勿混用）：
#   SINGLE_RESULT_THRESHOLD   成功结果的常规落盘阈值（用户可配 single_result_threshold）
#   MESSAGE_TOTAL_THRESHOLD   整批消息合计预算，超了才按大小补落盘
#   _FAILURE_PERSIST_LIMIT    失败结果兜底（本函数新增，不随用户配置变）
#   _HARD_PERSIST_LIMIT       单条绝对上限（凌驾于一切豁免之上）


def needs_persist(
    content_len: int,
    success: bool,
    single_threshold: int,
    command_error: bool,
    hard_limit: int = _HARD_PERSIST_LIMIT,
    failure_limit: int = _FAILURE_PERSIST_LIMIT,
) -> bool:
    """单条工具结果是否应落盘（process 与 tool_offload.should_apply 同源判定）。

    command_error: 调用方已判定的「失败结果命中 command_error_threshold」（含
    threshold is not None 前置），本函数不重复判 None，避免阈值被当成 0。

    三档与现状对齐：bash 类失败 >4K 仍落（保住已修好的 820 条）、非 bash 失败
    >50K 新增落盘、任意结果 >200K 无条件落盘、成功结果仍走单结果阈值。
    """
    if content_len > hard_limit:
        return True
    if not success:
        if command_error:
            return True
        return content_len > failure_limit
    return content_len > single_threshold


def is_command_failure(result: Dict[str, Any]) -> bool:
    content = result.get("content")
    return (
        result.get("success") is False
        and isinstance(content, str)
        and content.startswith(("Command exited with code ", "[Error] Command exited with code "))
    )


# 与 str.splitlines() 同口径，包括 CRLF、独立 CR 和 Unicode 分隔符。
_LINE_SEPARATORS = r"\n\r\v\f\x1c-\x1e\x85\u2028\u2029"
_LINE_BREAK = re.compile(rf"\r\n|[{_LINE_SEPARATORS}]")
# 一次搜索整段日志，避免逐行创建字符串和执行正则。E 后的空白不能跨行。
_DIAGNOSTIC = re.compile(
    rf"(?=[aeft])(?:(?<=[{_LINE_SEPARATORS}])(?:E[^\S{_LINE_SEPARATORS}]|FAILED\b|ERROR\b|Traceback\b)"
    r"|\b(?:AssertionError|error CS\d+|error\[E\d+\]))",
    re.I,
)


def _command_failure_preview(content: str, file_path: str) -> str:
    first = _LINE_BREAK.search(content)
    # 某些工具把失败原因和几 MB 的原始响应写在同一行，首行也必须限长。
    header_len = first.start() if first else len(content)
    header = content[:256] + "…" if header_len > 256 else content[:header_len]
    middle = ""
    if first and (error := _DIAGNOSTIC.search(content, first.end())):
        # 从出错行前两行起，保留到出错行后六行；不重复第一行的命令状态。
        recent = deque(_LINE_BREAK.finditer(content, 0, error.start()), maxlen=3)
        start = recent[0].end()
        # 合并 CRLF 最多把长度减半，只在有边界的片段上拆行。
        rows = content[start : start + 2202].splitlines()
        middle = "\n".join(rows[: len(recent) + 6])[:1100]
    tail = "\n".join(content[-2002:].splitlines()[-12:])[-1000:]
    excerpt = "\n".join(part for part in (middle if middle not in tail else "", tail) if part)
    return f"<persisted-output>\n{header}\n完整日志（用 read 分段读取）：{file_path}\n{excerpt}\n</persisted-output>"


_WRAP_WIDTH = 100
_CHUNK_CHARS = 640 * _WRAP_WIDTH


def _payload_chunks(content: str, wrap: bool) -> Iterator[bytes]:
    """按字符分块，保持原有每 100 字符换行、末尾无额外换行和孤立代理项替换规则。"""
    for start in range(0, len(content), _CHUNK_CHARS):
        chunk = content[start : start + _CHUNK_CHARS]
        if wrap:
            if start:
                yield b"\n"
            chunk = "\n".join(chunk[i : i + _WRAP_WIDTH] for i in range(0, len(chunk), _WRAP_WIDTH))
        yield chunk.encode("utf-8", errors="replace")


def _load_skip_tools() -> frozenset:
    """免落盘工具名单：系统插件 config_schema 声明（主程序不写死工具名）。

    配置项 `offload_skip_tools` 为逗号分隔的工具名；缺省回退空集合
    （正式来源是工具注册时的 metadata["no_offload"]，见 ToolOffloadTier._skip）。
    """
    try:
        from ..dependencies import context_settings

        return context_settings.offload_skip_tools()
    except Exception:
        return frozenset()


# 应被跳过的工具结果 (返回小、结构化、不能被截断)
SKIP_TOOLS = _load_skip_tools()


def _clip_meta_args(value: Any, limit: int = _META_ARGS_MAX_CHARS) -> Any:
    """把 arguments 里的长字符串裁到 limit 字符，容器结构保持不变。"""
    if isinstance(value, str):
        if len(value) <= limit:
            return value
        return f"{value[:limit]}…（原文 {len(value)} 字符已省略）"
    if isinstance(value, dict):
        return {k: _clip_meta_args(v, limit) for k, v in value.items()}
    if isinstance(value, list):
        return [_clip_meta_args(v, limit) for v in value]
    return value


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("JSON 有重复字段，保留原文")
    return fields


def _exact_float(token: str) -> float:
    value = float(token)
    try:
        if math.isfinite(value) and Decimal(str(value)) == Decimal(token):
            return value
    except InvalidOperation:
        pass
    raise ValueError("JSON 数字无法无损往返，保留原文")


def load_tool_json(text: str) -> Any:
    """落盘、预览与骨架化共用。大整数由 Python 保留，无法无损重编码时交回原文。"""
    return stdjson.loads(
        text.strip(), object_pairs_hook=_unique_fields, parse_float=_exact_float, parse_constant=_exact_float
    )


def _shorten_value(val: Any, max_len: int = 120) -> str:
    """将 JSON 值截断为简洁的可读字符串"""
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (int, float)):
        return str(val)
    if isinstance(val, str):
        if len(val) > max_len:
            return stdjson.dumps(val[:max_len] + "...", ensure_ascii=False)
        return stdjson.dumps(val, ensure_ascii=False)
    if isinstance(val, dict):
        return f"{{{len(val)} keys}}"
    if isinstance(val, list):
        return f"[{len(val)} items]"
    return stdjson.dumps(val, ensure_ascii=False)[:max_len]


@dataclass
class PersistStats:
    """单轮工具执行的持久化统计"""

    persisted_count: int = 0
    kept_count: int = 0
    total_chars_before: int = 0
    total_chars_after: int = 0
    saved_chars: int = 0
    file_paths: List[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "persisted_count": self.persisted_count,
            "kept_count": self.kept_count,
            "total_chars_before": self.total_chars_before,
            "total_chars_after": self.total_chars_after,
            "saved_chars": self.saved_chars,
            "file_paths": list(self.file_paths),
        }


def _freeze_key(result: dict) -> str | int:
    # 缺失或结构异常的 ID 不能用作字典键，也不能让两份无关结果复用同一路径。
    key = result.get("tool_call_id")
    return key if isinstance(key, (str, int)) else ""


class ToolResultPersister:
    """工具结果持久化器 (单例, 按 session_id 隔离)"""

    def __init__(self, session_id: str, *, app_data_root: Path | None = None):
        self._session_id = session_id
        # 路径: {app_data_dir}/projects/{session_id}/tool-results/
        folder = session_id
        if folder and (Path(folder).name != folder or folder in (".", "..") or ":" in folder):
            folder = hashlib.sha256(folder.encode()).hexdigest()
        data_root = app_data_root if app_data_root is not None else base_paths.get_app_data_dir()
        self._root_dir = data_root / "projects" / folder / "tool-results"
        self._root_dir.mkdir(parents=True, exist_ok=True)
        # 只冻结同一调用、同一内容的替换决策。路径始终由实际写入内容确定。
        self._frozen: set[tuple[str | int, int]] = set()
        logger.info(f"[Persist] 工具结果持久化目录: {self._root_dir}")

    @staticmethod
    def is_persisted_output(text: str) -> bool:
        """只识别完整预览块，普通日志或源代码中的标签仍须受预算限制。"""
        if not _PERSISTED_PREFIX.match(text):
            return False
        return text.rstrip().endswith(("</persisted-output>", "</persisted-output>\n\n" + _PERSISTED_FOOTER))

    def process(
        self,
        tool_results: List[Dict[str, Any]],
        single_threshold: int = SINGLE_RESULT_THRESHOLD,
        total_threshold: int = MESSAGE_TOTAL_THRESHOLD,
        command_error_threshold: int | None = None,
    ) -> Tuple[List[Dict[str, Any]], PersistStats]:
        """
        入口: 处理一批 tool_result, 返回 (处理后结果, 统计)

        Args:
            tool_results: 运行时 产出的 list[dict],
                每个 dict 形如:
                {
                    "role": "tool",
                    "tool_call_id": "call_xxx",
                    "name": "read",
                    "content": "...原始内容...",
                    "success": True,
                    ...
                }
            single_threshold: 单结果落盘阈值（字符），由 system-context 插件配置传入
            total_threshold: 消息级合计落盘阈值（字符），同上

        Returns:
            (处理后 tool_results, 统计信息)
        """
        stats = PersistStats()
        if not tool_results:
            return tool_results, stats

        # 单条阈值与整批预算共用同一个替换入口。原始长度只统计一次。
        for r in tool_results:
            content = r.get("content", "")
            if not isinstance(content, str):
                content = str(content) if content is not None else ""
                r["content"] = content
            size = len(content)
            stats.total_chars_before += size
            stats.total_chars_after += size
            if not size or self.is_persisted_output(content):
                continue

            success = r.get("success", True)
            command_failure = command_error_threshold is not None and is_command_failure(r)
            forced = size > _HARD_PERSIST_LIMIT or (success is False and size > _FAILURE_PERSIST_LIMIT)
            if not forced and (r.get("name", "") in SKIP_TOOLS or (not success and not command_failure)):
                continue
            command_error = command_failure and command_error_threshold is not None and size > command_error_threshold
            if needs_persist(size, success, single_threshold, command_error) or (
                self._frozen and (_freeze_key(r), hash(content)) in self._frozen
            ):
                self._offload(r, stats, failure=command_failure or (forced and success is False))

        # 仅在合计仍超预算时排序，优先保留原本就短的结果。
        if stats.total_chars_after > total_threshold:
            candidates = (
                r
                for r in tool_results
                if len(r.get("content", "")) >= 1000
                and r.get("name") not in SKIP_TOOLS
                and r.get("success", True)
                and not self.is_persisted_output(r["content"])
            )
            for r in sorted(candidates, key=lambda row: len(row["content"]), reverse=True):
                if stats.total_chars_after <= total_threshold:
                    break
                self._offload(r, stats, by_budget=True)

        stats.kept_count = len(tool_results) - stats.persisted_count
        stats.saved_chars = stats.total_chars_before - stats.total_chars_after

        if stats.persisted_count > 0:
            logger.info(
                f"[Persist] 持久化 {stats.persisted_count} 条, "
                f"节省 {stats.saved_chars // 1024}KB "
                f"({stats.total_chars_before // 1024}KB -> "
                f"{stats.total_chars_after // 1024}KB), "
                f"冻结 {len(self._frozen)} 个结果"
            )

        return tool_results, stats

    # ============== 私有方法 ==============

    def _offload(self, result: dict, stats: PersistStats, *, failure: bool = False, by_budget: bool = False) -> None:
        content = result["content"]
        size = len(content)
        # 纯 ASCII 短文本会被预览完整复制，写盘反而使消息变长。结构化 JSON 仍可缩短。
        if by_budget and size <= PREVIEW_BYTES and content.isascii() and not _JSON_PREFIX.match(content):
            return
        call_id = _freeze_key(result)
        try:
            # 重试可能复用调用 ID，且旧文件可能已被清理。由 _persist 核对内容路径和文件。
            path = self._persist(result, content)
        except Exception as exc:
            logger.exception(f"[Persist] 持久化失败, 保留原结果: {exc}")
            return
        block = (
            _command_failure_preview(content, path) if failure else self._render_persisted_block(size, path, content)
        )
        if by_budget and len(block) >= size:
            return
        if call_id:
            self._frozen.add((call_id, hash(content)))
        result["content"] = block
        stats.total_chars_after += len(block) - size
        stats.persisted_count += 1
        stats.file_paths.append(path)

    @staticmethod
    def _try_format_content(content: str, wrap_width: int = _WRAP_WIDTH) -> str:
        """
        尝试格式化内容以提高 LLM 可读性。

        - JSON 内容: prettify 为带缩进的多行格式
        - 非 JSON 超长单行: 在合理宽度强制换行, 防止 LLM 无法定位行尾

        核心目的: 避免单行超长内容写入磁盘后, 读取时拿到单行巨文无法解析,
        导致"读取→超长结果→再次固化"的死循环。
        """
        # 1) JSON 内容 -> prettify
        if _JSON_PREFIX.match(content):
            try:
                parsed = load_tool_json(content)
                return orjson.dumps(parsed, option=orjson.OPT_INDENT_2).decode("utf-8")
            except stdjson.JSONDecodeError:
                pass  # 普通日志也可能以 [ 开头
            except TypeError, ValueError, RecursionError:
                return content  # 包括超过 orjson 整数范围的值，不能强制折行破坏 JSON

        # 2) 非 JSON 超长单行 -> 强制换行
        #    如果全文没有换行符且超长, 在 wrap_width 处插入换行
        #    (对 base64 等无自然断点的内容尤为关键)
        if "\n" not in content and len(content) > wrap_width:
            lines: List[str] = []
            for i in range(0, len(content), wrap_width):
                lines.append(content[i : i + wrap_width])
            return "\n".join(lines)

        return content

    def persist_original(self, result: Dict[str, Any], content: str) -> str:
        """提取重点时按原始文本存档，复用会话目录、原子写入与元信息。"""
        return self._persist(result, content, original=True)

    def _persist(self, r: Dict[str, Any], content: str, *, original: bool = False) -> str:
        """
        把工具结果完整内容写入磁盘
        Returns: 持久化文件绝对路径
        """
        tc_id = r.get("tool_call_id", "unknown")
        name = r.get("name", "unknown")

        # 大段日志、原文和无换行输出按块编码。先计算原有文件名，重复结果无需再次写盘。
        if len(content) > _CHUNK_CHARS and (original or not _JSON_PREFIX.match(content)):
            wrap = not original and "\n" not in content
            formatted_chars = len(content) + ((len(content) - 1) // _WRAP_WIDTH if wrap else 0)
            was_formatted = wrap
            digest = hashlib.sha256()
            for chunk in _payload_chunks(content, wrap):
                digest.update(chunk)
            content_hash = digest.hexdigest()[:16]
            payload = _payload_chunks(content, wrap)
        else:
            formatted = content if original else self._try_format_content(content)
            formatted_chars = len(formatted)
            was_formatted = formatted != content
            payload = formatted.encode("utf-8", errors="replace")
            content_hash = hashlib.sha256(payload).hexdigest()[:16]
        ts = int(time.time() * 1000)
        # 同一结果在恢复/重试后仍生成相同引用；调用 ID 来自供应商，不直接用作路径。
        call_hash = hashlib.sha256(str(tc_id).encode()).hexdigest()[:16]
        filename = f"{call_hash}_{content_hash}.txt"
        file_path = self._root_dir / filename

        # 写完整内容 (已格式化为多行, LLM 可直接读取)
        meta_path = file_path.with_suffix(".meta.json")
        if file_path.exists() and meta_path.exists():
            return str(file_path.resolve())
        self._root_dir.mkdir(parents=True, exist_ok=True)
        self._write_atomic(file_path, payload)
        del payload
        # 写元信息 (调试/审计用)
        meta = {
            "tool_call_id": tc_id,
            "tool_name": name,
            "arguments": _clip_meta_args(r.get("arguments", {})),
            "original_chars": len(content),
            "formatted_chars": formatted_chars,
            "was_formatted": was_formatted,
            "saved_at": ts,
            "session_id": self._session_id,
        }
        self._write_atomic(meta_path, orjson.dumps(meta, option=orjson.OPT_INDENT_2))
        return str(file_path.resolve())

    @staticmethod
    def _write_atomic(path: Path, data: bytes | Iterable[bytes]) -> None:
        with NamedTemporaryFile(dir=path.parent, delete_on_close=False) as tmp:
            if isinstance(data, bytes):
                tmp.write(data)
            else:
                tmp.writelines(data)
            tmp.close()
            Path(tmp.name).replace(path)

    @staticmethod
    def _render_json_preview(content: str, max_chars: int = 2000) -> str:
        """
        为 JSON 内容生成结构化预览 (而非原始字节截断)。

        对于单行 JSON 这种 LLM 无法直接解析的格式，生成带结构的预览，
        展示根级 key/array 数量和部分示例值，避免截断在 JSON 中间。

        Returns:
            格式化后的预览字符串 (可能为空: 非 JSON 或解析失败)
        """
        if not _JSON_PREFIX.match(content):
            return ""

        try:
            parsed = load_tool_json(content)
        except TypeError, ValueError, RecursionError:
            return ""

        # 收集结构信息
        lines: List[str] = []
        if isinstance(parsed, dict):
            lines.append(f"JSON Object with {len(parsed)} keys:")
            # 展示前几对 key-value (值太长则截断)
            for i, (k, v) in enumerate(parsed.items()):
                if i >= 8:  # 最多展示 8 个 key
                    remaining = len(parsed) - i
                    lines.append(f"  ... and {remaining} more keys")
                    break
                val_str = _shorten_value(v, 120)
                lines.append(f'  "{k[:max_chars]}": {val_str}')
        elif isinstance(parsed, list):
            lines.append(f"JSON Array with {len(parsed)} items:")
            for i, item in enumerate(parsed):
                if i >= 6:  # 最多展示 6 个
                    remaining = len(parsed) - i
                    lines.append(f"  ... and {remaining} more items")
                    break
                val_str = _shorten_value(item, 160)
                lines.append(f"  [{i}] {val_str}")

        preview = "\n".join(lines)
        # 确保不超过 max_chars
        if len(preview) > max_chars:
            preview = preview[:max_chars] + "\n... (truncated)"

        return preview

    def _render_persisted_block(
        self,
        original_len: int,
        file_path: str,
        preview_text: str,
    ) -> str:
        """
        渲染 <persisted-output> 块 - 与 Claude Code 格式对齐

        关键: 同一 file_path + original_len 渲染出的字节必须稳定 (Prompt Cache 友好)

        增强:
          - JSON 内容自动转为结构化预览 (展示 key/数量/示例值)
          - 非 JSON 内容保持原始字节截断
        """
        size_kb = original_len / 1024

        preview = self._render_json_preview(preview_text, max_chars=PREVIEW_BYTES)
        if preview:
            label = "structured"
        else:
            # UTF-8 的每个字符至少占一字节。跨字符边界仍使用替换符。
            label = f"first {PREVIEW_BYTES} B"
            preview_bytes = preview_text[:PREVIEW_BYTES].encode("utf-8", errors="replace")[:PREVIEW_BYTES]
            preview = preview_bytes.decode("utf-8", errors="replace") + "\n..."
        return (
            f"<persisted-output>\n"
            f"Output too large ({size_kb:.1f} KB). "
            f"Full output saved to: {file_path}\n\n"
            f"Preview ({label}):\n{preview}\n"
            "</persisted-output>\n\n"
            f"{_PERSISTED_FOOTER}"
        )
