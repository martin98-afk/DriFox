"""按 UTF-8 字节预算保留单条工具结果的首尾。

截断时把完整原文落盘到会话工具结果目录，并把文件路径写回标记，模型需要细节可按路径回读。
"""

from __future__ import annotations

import json

from app.core.tools.tool_result_persister import ToolResultPersister
from app.plugins.contracts.context_policy import CACHE_NONE, STAGE_INGEST, TierOutcome, needs_tool_projection
from app.plugins.contracts.plugin_config import PluginConfigValues
from app.plugins.sdk import caps_for, prune_skip_tools, resolve_context_limit, tool_registry_api


_DEFAULT_TOOL_TOKENS = 10_000
_MIN_TOOL_TOKENS = 512
_MAX_TOOL_SHARE = 0.10
_OUTPUT_RESERVE = 4_096


def truncate_middle(text: str, tokens: int, path: str = "") -> str:
    """保留首尾，省略数按超出预算的字节数向上取整；有文件路径时把路径写回标记。"""
    limit = tokens * 4
    if len(text) <= tokens:
        return text
    data = text.encode("utf-8")
    if len(data) <= limit:
        return text
    head = data[: limit // 2].decode("utf-8", "ignore")
    tail = data[len(data) - limit // 2 :].decode("utf-8", "ignore")
    removed = (len(data) - limit + 3) // 4
    marker = f"…{removed} tokens truncated…"
    if path:
        marker = f"…{removed} tokens truncated（完整内容：{path}，可用 read 分段读取）…"
    return f"{head}{marker}{tail}"


def _truncate_content(content, tokens: int, path: str = ""):
    if isinstance(content, str):
        return truncate_middle(content, tokens, path)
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
        result.append({**part, "text": truncate_middle(text, tokens)})
        tokens -= (len(text.encode("utf-8")) + 3) // 4
    if omitted:
        result.append({"type": "text", "text": f"[omitted {omitted} text items ...]"})
    return result


def _make_persister(view):
    sid = str(getattr(view, "session_id", "") or "")
    root = getattr(view, "artifact_root", None)
    if not sid and root is None:
        return None
    try:
        return ToolResultPersister(sid, app_data_root=root)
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
        skip = prune_skip_tools()
        api = tool_registry_api("read", module_globals=globals())
        exempt = api["is_no_prune"] if api else None
        persister = None
        result = []
        changed = 0
        for msg in view.messages:
            name = msg.get("name", "")
            content = msg.get("content")
            if needs_tool_projection(msg) and name not in skip and not (name and exempt and exempt(name)):
                if not (isinstance(content, str) and "<persisted-output>" in content):
                    text = _truncate_content(content, tokens)
                    if text != content:
                        # 无会话的样例允许纯预览。真实会话先确保原文可回读，写失败时保留原消息。
                        if getattr(view, "session_id", "") or getattr(view, "artifact_root", None) is not None:
                            if persister is None:
                                persister = _make_persister(view)
                            original = content
                            if isinstance(content, list):
                                original = json.dumps(
                                    [part for part in content if isinstance(part, dict)
                                     and part.get("type") in ("text", "input_text", "output_text")],
                                    ensure_ascii=False,
                                )
                            try:
                                path = persister.persist_original(msg, original) if persister else ""
                            except Exception:
                                path = ""
                            if not path:
                                result.append(msg)
                                continue
                            if isinstance(content, str):
                                text = truncate_middle(content, tokens, path)
                            elif isinstance(text, list):
                                text.append({"type": "text", "text": f"（完整内容：{path}，可用 read 分段读取）"})
                        msg = {**msg, "content": text, "_context_ingested": True}
                        changed += 1
            result.append(msg)
        return TierOutcome(result, note=f"截断 {changed} 条工具结果") if changed else TierOutcome.skip()


def register(registry):
    registry.register(CodexToolOutputTier())
