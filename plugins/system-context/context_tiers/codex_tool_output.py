"""按 UTF-8 字节预算保留单条工具结果的首尾。

截断时把完整原文落盘到会话工具结果目录，并把文件路径写回标记，模型需要细节可按路径回读。
"""

from __future__ import annotations

import json
import re

from drifox_zero.sdk import (
    CACHE_NONE,
    STAGE_INGEST,
    PluginConfigValues,
    TierOutcome,
    caps_for,
    needs_tool_projection,
    prune_skip_tools,
    resolve_context_limit,
    tool_registry_api,
    use,
)

tool_result_persister = use("service.tool_service:tool_result_persister")


_DEFAULT_TOOL_TOKENS = 10_000
_MIN_TOOL_TOKENS = 512
_MAX_TOOL_SHARE = 0.10
_OUTPUT_RESERVE = 4_096


# 前缀与关键词都不以空白开头，连续空白无需逐字符回溯。
_ERROR_LINE = (
    r"[ \t]*+(?:(?:\[[^\]\r\n]*\]|[\d:.T+-]+)[ \t]++)*+"
    r"(?:error\b|failed\b|fatal\b|panic\b|traceback\b|exception\b|错误|失败|异常)[^\r\n]*"
)
_DIAGNOSTIC = re.compile(r"^(" + _ERROR_LINE + ")", re.I | re.M)
_AFTER_NEWLINE = re.compile(r"\n(" + _ERROR_LINE + ")", re.I)


def _diagnostics(text: str, budget: int, head: int, tail: int) -> str:
    """只抽取被首尾省略的完整错误行，不将工具内容提升为用户指令。"""
    if budget <= 0 or "\n" not in text:
        return ""
    rows = []
    pos = 0
    line = 1
    # 有保留前缀时，每个候选行前必有换行。用字面量定位，跳过行内字符。
    # 多读一个字符，以排除在 tail 处被截断的诊断行。
    pattern = _AFTER_NEWLINE if head else _DIAGNOSTIC
    for hit in pattern.finditer(text, max(0, head - 1), tail + 1):
        start, end = hit.span(1)
        if end > tail or end - start > budget:
            continue
        line += text.count("\n", pos, start)
        pos = start
        row = f"\n{line} │ {hit[1].strip()}"
        size = len(row.encode("utf-8"))
        if size <= budget:
            rows.append(row)
            budget -= size
        if budget <= 0:
            break
    return "".join(rows) + "\n" if rows else ""


def _byte_edges(data: str | bytes, half: int) -> tuple[str, str]:
    if isinstance(data, str):
        return data[:half], data[-half:] if half else ""
    return data[:half].decode("utf-8", "ignore"), data[-half:].decode("utf-8", "ignore") if half else ""


def truncate_middle(text: str, tokens: int, path: str = "", diagnostic_percent: int = 25) -> str:
    """错误行从原本的首尾预算扣除，原文仍由路径回读。"""
    if len(text) <= tokens:
        return text
    data = text if text.isascii() else text.encode("utf-8")
    return _truncate_bytes(text, data, tokens, path, diagnostic_percent)


def _truncate_bytes(text: str, data: str | bytes, tokens: int, path: str, diagnostic_percent: int) -> str:
    """ASCII 原文可按字节切片。多字节内容复用计量时的 UTF-8 字节串。"""
    limit = tokens * 4
    if len(data) <= limit:
        return text
    head, tail = _byte_edges(data, limit // 2)
    diagnostics = _diagnostics(text, limit * diagnostic_percent // 100, len(head), len(text) - len(tail))
    if diagnostics:
        half = max(0, (limit - len(diagnostics.encode("utf-8"))) // 2)
        head, tail = _byte_edges(data, half)
    removed = (len(data) - limit + 3) // 4
    marker = f"…{removed} tokens truncated…"
    if path:
        marker = f"…{removed} tokens truncated（完整内容：{path}，可用 read 分段读取）…"
    return f"{head}{marker}{diagnostics}{tail}"


def _truncate_content(content, tokens: int, diagnostic_percent: int):
    if not isinstance(content, list):
        return content
    result = []
    omitted = 0
    for part in content:
        if not isinstance(part, dict) or part.get("type") not in ("text", "input_text", "output_text"):
            result.append(part)
            continue
        text = str(part.get("text") or "")
        if not text:
            result.append(part)
            continue
        if tokens <= 0:
            omitted += 1
            continue
        data = text if text.isascii() else text.encode("utf-8")
        result.append({**part, "text": _truncate_bytes(text, data, tokens, "", diagnostic_percent)})
        tokens -= (len(data) + 3) // 4
    if omitted:
        result.append({"type": "text", "text": f"[omitted {omitted} text items ...]"})
    return result


def _make_persister(view):
    sid = str(getattr(view, "session_id", "") or "")
    root = getattr(view, "artifact_root", None)
    if not sid and root is None:
        return None
    try:
        return tool_result_persister.ToolResultPersister(sid, app_data_root=root)
    except Exception:
        return None


class CodexToolOutputTier:
    id = "codex_tool_output"
    label = "单条工具结果限额"
    description = "长结果优先落盘，剩余文本按 UTF-8 字节预算保留首尾并写回完整内容路径，免裁剪工具不变"
    order = 20
    stages = frozenset({STAGE_INGEST})
    cache_impact = CACHE_NONE
    preview_safe = True
    preview_sample = "开始\n" + "工具返回的中间数据" * 2400 + "\n结束"
    per_message = True

    @staticmethod
    def _budget_tokens(view, configured: int) -> int:
        """按模型窗口给单条工具结果分配预算，配置值作为上限。"""
        try:
            window = max(1, int(view.hard_limit or resolve_context_limit(view.llm_config or {})))
        except Exception:
            return max(1, configured)
        # 单条结果最多占有效窗口的一小部分，并给回复与协议开销留出空间。
        available = max(_MIN_TOOL_TOKENS, window - _OUTPUT_RESERVE)
        dynamic = max(_MIN_TOOL_TOKENS, int(available * _MAX_TOOL_SHARE))
        return max(1, min(configured, dynamic))

    def should_apply(self, view) -> bool:
        return any(needs_tool_projection(msg) for msg in view.messages)

    def apply(self, view) -> TierOutcome:
        read = caps_for("plugin.config.read", plugin="system-context", surface="tool")
        config = PluginConfigValues(read() if read else {})
        configured = max(1, config.get_int("codex_tool_tokens", _DEFAULT_TOOL_TOKENS))
        # Codex 的 history.rs 为工具结果序列化预留额外 20%。
        tokens = self._budget_tokens(view, configured) * 6 // 5
        diagnostic_percent = min(50, max(0, config.get_int("codex_diagnostic_percent", 25)))
        skip = prune_skip_tools()
        api = tool_registry_api("read", module_globals=globals())
        exempt = api["is_no_prune"] if api else None
        persister = None
        result = []
        changed = 0
        for msg in view.messages:
            name = msg.get("name", "")
            content = msg.get("content")
            if not needs_tool_projection(msg) or name in skip or (name and exempt and exempt(name)):
                result.append(msg)
                continue
            if isinstance(content, str):
                # 落盘也需要编码原文，不让整份字节副本跨越文件写入。
                if (
                    "<persisted-output>" in content
                    or len(content) <= tokens
                    or (len(content) if content.isascii() else len(content.encode("utf-8"))) <= tokens * 4
                ):
                    result.append(msg)
                    continue
                text = content
            else:
                text = _truncate_content(content, tokens, diagnostic_percent)
                if text == content:
                    result.append(msg)
                    continue
            path = ""
            # 无会话样例允许纯预览。真实会话先确保原文可回读。
            if getattr(view, "session_id", "") or getattr(view, "artifact_root", None) is not None:
                if persister is None:
                    persister = _make_persister(view)
                try:
                    original = (
                        content
                        if isinstance(content, str)
                        else json.dumps(
                            [
                                part
                                for part in content
                                if isinstance(part, dict) and part.get("type") in ("text", "input_text", "output_text")
                            ],
                            ensure_ascii=False,
                        )
                    )
                    path = persister.persist_original(msg, original) if persister else ""
                except Exception:
                    path = ""
                if not path:
                    result.append(msg)
                    continue
            if isinstance(content, str):
                text = truncate_middle(content, tokens, path, diagnostic_percent)
            elif path and isinstance(text, list):
                text.append({"type": "text", "text": f"（完整内容：{path}，可用 read 分段读取）"})
            msg = {**msg, "content": text, "_context_ingested": True}
            changed += 1
            result.append(msg)
        return TierOutcome(result, note=f"截断 {changed} 条工具结果") if changed else TierOutcome.skip()


def register(registry):
    registry["context.tier.register"](CodexToolOutputTier())
