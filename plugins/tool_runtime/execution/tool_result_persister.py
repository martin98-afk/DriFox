# -*- coding: utf-8 -*-
"""
工具结果持久化器 - 借鉴 Claude Code 的入口管控策略

核心职责:
  1. 单结果 > single_threshold (默认 50,000) 字符 -> 持久化到磁盘
  2. 消息级预算 > total_threshold (默认 200,000) 字符 -> 按大小排序持久化最大的几个
  3. 替换 content 为 <persisted-output> 块 + 2000 字节预览 + 文件路径
  4. 替换决策冻结 (预览字符串必须稳定 -> 保护 Prompt Cache)

设计原则:
  - 在 ToolExecutor 之后、消息拼接之前执行 ("入口管控")
  - 完全无 LLM API 调用 (磁盘写入是最低代价防线)
  - 失败回退: 持久化失败时保留原 content (不阻塞工具链)
  - 持久化时自动格式化 JSON 内容 (防止单行 JSON 导致 LLM 无法读取的死循环)

参考:
  - Claude Code src/constants/toolLimits.ts
  - Claude Code 5 层上下文结构
"""

import hashlib
import json as stdjson
import re
import time
from collections import deque
from collections.abc import Iterable, Iterator
from pathlib import Path
from tempfile import NamedTemporaryFile
from dataclasses import dataclass, field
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
_PERSISTED_PREFIX = re.compile(r"\s*+<persisted-output>")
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
_LINE_BREAK = re.compile(r"\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]")
_ERROR_START = re.compile(r"E\s+|FAILED\b|ERROR\b|Traceback\b", re.I)
_ERROR_DETAIL = re.compile(r"\b(?:AssertionError|error CS\d+|error\[E\d+\])", re.I)


def _line_ranges(content: str) -> Iterator[tuple[int, int]]:
    start = 0
    for match in _LINE_BREAK.finditer(content):
        yield start, match.start()
        start = match.end()
    if start < len(content):
        yield start, len(content)


def _command_failure_preview(content: str, file_path: str) -> str:
    # 只定位首个错误附近的行。单行也可能有数百万字符，不能先拆开全部输出。
    from itertools import islice

    lines = _line_ranges(content)
    first = next(lines, (0, 0))
    recent = deque(maxlen=2)
    middle = ""
    for start, end in lines:
        # 行内诊断都含有 Error。极长的无关行先用字符串搜索排除，避免逐字符跑正则。
        if _ERROR_START.match(content, start, end) or (
            (end - start < 1024 or any(content.find(rr, start, end) >= 0 for rr in ("rr", "rR", "Rr", "RR")))
            and _ERROR_DETAIL.search(content, start, end)
        ):
            selected = (*recent, (start, end), *islice(lines, 6))
            middle = "\n".join(content[a : min(b, a + 1100)] for a, b in selected)[:1100]
            break
        recent.append((start, end))
    # 合并 CRLF 最多把长度减半，额外留一个分隔符以覆盖末尾换行。
    tail = "\n".join(content[-2002:].splitlines()[-12:])[-1000:]
    excerpt = "\n".join(part for part in (middle if middle not in tail else "", tail) if part)
    return f"<persisted-output>\n{content[:first[1]]}\n完整日志（用 read 分段读取）：{file_path}\n{excerpt}\n</persisted-output>"


_CHUNK_CHARS = 64_000
_WRAP_WIDTH = 100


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
        # 替换决策冻结表: {tool_call_id: persisted_file_path}
        # 后续每轮 LLM 调用都用同一份预览重新注入, 保证前缀字节级稳定
        self._frozen: Dict[str, str] = {}
        logger.info(f"[Persist] 工具结果持久化目录: {self._root_dir}")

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
            tool_results: chat_worker 产出的 list[dict],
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

        # 0) 统计处理前大小 (规整为 str, 避免非字符串类型让 len 报错)
        for r in tool_results:
            content = r.get("content", "")
            if not isinstance(content, str):
                content = str(content) if content is not None else ""
                r["content"] = content
            stats.total_chars_before += len(content)

        # 1) 第一轮: 单结果截断
        #    把 > 50K 的结果替换为 <persisted-output>
        for r in tool_results:
            name = r.get("name", "")
            content = r.get("content", "") or ""

            # 跳过规则: 失败结果 / 跳过工具 / 空内容（兜底阈值例外，见 needs_persist）
            success = r.get("success", True)
            content_len = len(content)
            stats.total_chars_after += content_len

            # 1) 防递归：已是固化块的内容不再套一层（异常超长块也不例外）
            if _PERSISTED_PREFIX.match(content):
                stats.kept_count += 1
                continue

            is_cf = command_error_threshold is not None and is_command_failure(r)
            hit_cf = is_cf and command_error_threshold is not None and content_len > command_error_threshold
            # 2) 兜底：>200K 任意结果 / 失败结果 >50K —— 绕过 SKIP_TOOLS 与失败跳过。
            #    适用范围：完整链路上 SKIP_TOOLS 已由 tool_offload.apply 的 indices
            #    前置排除（同源集合，实测 same set），此处的绕过只在直接调 process
            #    的路径（测试/脚本/其他调用方）生效；保留是为了表达「>200K 优先于名单」。
            forced = content_len > _HARD_PERSIST_LIMIT or (
                success is False and content_len > _FAILURE_PERSIST_LIMIT
            )
            if not forced:
                # 3/4/5) 跳过工具 / 空内容 / 非 bash 格式的失败结果
                if name in SKIP_TOOLS or content_len == 0:
                    stats.kept_count += 1
                    continue
                if not success and not is_cf:
                    stats.kept_count += 1
                    continue

            tc_id = r.get("tool_call_id", "")
            # 已冻结的结果复用路径和预览。
            if tc_id in self._frozen or needs_persist(
                content_len, success, single_threshold, hit_cf
            ):
                try:
                    persisted_path = self._frozen.get(tc_id) or self._persist(r, content)
                except Exception as e:
                    logger.exception(f"[Persist] 持久化失败, 保留原结果: {e}")
                    stats.kept_count += 1
                    continue
                new_content = (
                    _command_failure_preview(content, persisted_path)
                    if is_cf or (forced and success is False)
                    else self._render_persisted_block(content_len, persisted_path, content)
                )
                if tc_id:
                    self._frozen[tc_id] = persisted_path
                stats.saved_chars += content_len - len(new_content)
                r["content"] = new_content
                stats.total_chars_after += len(new_content) - content_len
                stats.persisted_count += 1
                stats.file_paths.append(persisted_path)
                continue

            stats.kept_count += 1

        # 2) 第二轮: 消息级预算
        #    总和超阈值时, 把"最大且未持久化"的几条再持久化
        total_after = sum(len(str(r.get("content", "") or "")) for r in tool_results)
        if total_after > total_threshold:
            # 按"原始长度"降序, 取仍然超限的 (跳过已持久化的)
            candidates = sorted(
                [
                    r
                    for r in tool_results
                    if r.get("name") not in SKIP_TOOLS
                    and r.get("success", True)
                    and r.get("tool_call_id", "") not in self._frozen
                    and not _PERSISTED_PREFIX.match(str(r.get("content", "") or ""))
                ],
                key=lambda r: len(str(r.get("content", "") or "")),
                reverse=True,
            )
            for r in candidates:
                if total_after <= total_threshold:
                    break
                content = r.get("content", "") or ""
                content_len = len(content)
                if content_len < 1000:  # 太小的就别持久化了
                    continue
                try:
                    persisted_path = self._persist(r, content)
                except Exception as e:
                    logger.exception(f"[Persist] 消息级持久化失败: {e}")
                    continue
                new_content = self._render_persisted_block(
                    original_len=content_len,
                    file_path=persisted_path,
                    preview_text=content,
                )
                self._frozen[r.get("tool_call_id", "")] = persisted_path
                saved = content_len - len(new_content)
                stats.saved_chars += saved
                total_after -= saved
                stats.persisted_count += 1
                stats.file_paths.append(persisted_path)
                r["content"] = new_content

        # 3) 最终统计
        stats.total_chars_after = sum(len(str(r.get("content", "") or "")) for r in tool_results)

        if stats.persisted_count > 0:
            logger.info(
                f"[Persist] 持久化 {stats.persisted_count} 条, "
                f"节省 {stats.saved_chars // 1024}KB "
                f"({stats.total_chars_before // 1024}KB -> "
                f"{stats.total_chars_after // 1024}KB), "
                f"冻结 {len(self._frozen)} 个 tool_call_id"
            )

        return tool_results, stats

    # ============== 私有方法 ==============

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
                parsed = orjson.loads(content.strip())
                return orjson.dumps(parsed, option=orjson.OPT_INDENT_2).decode("utf-8")
            except (orjson.JSONDecodeError, TypeError, ValueError):
                pass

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
            parsed = orjson.loads(content.strip())
        except (orjson.JSONDecodeError, TypeError, ValueError):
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
                lines.append(f'  "{k}": {val_str}')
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

        # 尝试生成 JSON 结构化预览
        json_preview = self._render_json_preview(preview_text, max_chars=PREVIEW_BYTES)

        if json_preview:
            # JSON 结构化预览
            block = (
                f"<persisted-output>\n"
                f"Output too large ({size_kb:.1f} KB). "
                f"Full output saved to: {file_path}\n"
                f"\n"
                f"Preview (structured):\n"
                f"{json_preview}\n"
                f"</persisted-output>\n"
                f"\n"
                f"The full content was truncated due to size limits. "
                f"Use the file path above to read it if needed."
            )
        else:
            # UTF-8 的每个字符至少占一字节。保留原字节截断规则，跨字符边界仍使用替换符。
            preview_bytes = preview_text[:PREVIEW_BYTES].encode("utf-8", errors="replace")[:PREVIEW_BYTES]
            preview = preview_bytes.decode("utf-8", errors="replace")
            block = (
                f"<persisted-output>\n"
                f"Output too large ({size_kb:.1f} KB). "
                f"Full output saved to: {file_path}\n"
                f"\n"
                f"Preview (first {PREVIEW_BYTES} B):\n"
                f"{preview}\n"
                f"...\n"
                f"</persisted-output>\n"
                f"\n"
                f"The full content was truncated due to size limits. "
                f"Use the file path above to read it if needed."
            )

        return block

