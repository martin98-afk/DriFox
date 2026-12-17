"""按 Codex 的历史输出预算在 UTF-8 边界保留两端，原文落盘仍由 system-context 负责。"""

from __future__ import annotations

from app.plugins.contracts.context_policy import CACHE_NONE, STAGE_INGEST, TierOutcome, needs_tool_projection
from app.plugins.contracts.plugin_config import PluginConfigValues
from app.plugins.sdk import caps_for, prune_skip_tools, tool_registry_api


def truncate_middle(text: str, tokens: int) -> str:
    """Codex 的标记在预算外，省略数按超出预算的字节数向上取整。"""
    limit = tokens * 4
    if len(text) <= tokens:
        return text
    data = text.encode("utf-8")
    if len(data) <= limit:
        return text
    head = data[: limit // 2].decode("utf-8", "ignore")
    tail = data[len(data) - limit // 2 :].decode("utf-8", "ignore")
    removed = (len(data) - limit + 3) // 4
    return f"{head}…{removed} tokens truncated…{tail}"


def _truncate_content(content, tokens: int):
    if isinstance(content, str):
        return truncate_middle(content, tokens)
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
            continue
        if tokens <= 0:
            omitted += 1
            continue
        result.append({**part, "text": truncate_middle(text, tokens)})
        tokens -= (len(text.encode("utf-8")) + 3) // 4
    if omitted:
        result.append({"type": "text", "text": f"[omitted {omitted} text items ...]"})
    return result


class CodexToolOutputTier:
    id = "codex_tool_output"
    resolver_id = "codex"
    label = "单条工具结果限额"
    description = "长结果优先落盘，剩余文本按 UTF-8 字节预算保留首尾，保留免裁剪工具"
    order = 20
    replaces = ("tool_result_shape", "tool_prune")
    stages = frozenset({STAGE_INGEST})
    cache_impact = CACHE_NONE
    preview_safe = True
    preview_sample = "开始\n" + "工具返回的中间数据" * 2400 + "\n结束"
    per_message = True

    def should_apply(self, view) -> bool:
        return any(needs_tool_projection(msg) for msg in view.messages)

    def apply(self, view) -> TierOutcome:
        read = caps_for("plugin.config.read", plugin="codex-context", surface="tool")
        config = PluginConfigValues(read() if read else {})
        # Codex 的 history.rs 为工具结果序列化预留额外 20%。
        tokens = max(1, config.get_int("codex_tool_tokens", 10000)) * 6 // 5
        skip = prune_skip_tools()
        api = tool_registry_api("read", module_globals=globals())
        exempt = api["is_no_prune"] if api else None
        result = []
        changed = 0
        for msg in view.messages:
            name = msg.get("name", "")
            if needs_tool_projection(msg) and name not in skip and not (name and exempt and exempt(name)):
                content = msg.get("content")
                if not (isinstance(content, str) and "<persisted-output>" in content):
                    text = _truncate_content(content, tokens)
                    if text != content:
                        msg = {**msg, "content": text, "_context_ingested": True}
                        changed += 1
            result.append(msg)
        return TierOutcome(result, note=f"截断 {changed} 条工具结果") if changed else TierOutcome.skip()


def register(registry):
    registry.register(CodexToolOutputTier())
