"""只在本次发送副本中折叠，原文仍在会话中。"""

from app.plugins.contracts.context_policy import CACHE_PRESERVE, STAGE_SEND, STAGE_UI, TierOutcome
from app.plugins.sdk import cfg_int, prune_skip_tools, tool_registry_api


class RepeatTier:
    id = "tool_repeat"
    label = "重复工具结果折叠"
    description = "保留首次结果，后续同工具、同状态且全文相同的结果回指首次调用。放在历史压缩前时仅折叠同组结果，避免引用被压缩掉。"
    stages = frozenset({STAGE_SEND, STAGE_UI})
    cache_impact = CACHE_PRESERVE
    order = 40
    pipeline_phase = 1
    default_enabled = False
    per_message = True
    preview_safe = True
    on_request = True

    @staticmethod
    def preview_sample(stage):
        content = "src/main.py:24  函数 validate 校验输入参数。\n" * 12
        calls = [
            {"id": key, "type": "function", "function": {"name": "search", "arguments": "{}"}}
            for key in ("first", "again", "changed")
        ]
        return {
            "messages": [
                {"role": "assistant", "content": "", "tool_calls": calls},
                *[
                    {
                        "role": "tool",
                        "name": "search",
                        "tool_call_id": call["id"],
                        "content": content + ("新增一行" if call["id"] == "changed" else ""),
                    }
                    for call in calls
                ],
            ]
        }

    @staticmethod
    def snapshot_key():
        return max(1, cfg_int("repeat_min_chars", 256))

    def should_apply(self, view):
        return sum(m.get("role") == "tool" for m in view.messages) > 1

    def apply(self, view):
        minimum = self.snapshot_key()
        skip = prune_skip_tools()
        api = tool_registry_api("read", module_globals=globals())
        first = {}
        result = list(view.messages)
        count = 0
        for i, msg in enumerate(view.messages):
            if msg.get("role") != "tool":
                if view.history_pending:
                    first.clear()
                continue
            text, name, call = msg.get("content"), msg.get("name"), msg.get("tool_call_id")
            if not isinstance(text, str) or len(text) < minimum or not name or not call:
                continue
            if name in skip or (api and api["is_no_prune"](name)):
                continue
            if any(
                marker in text
                for marker in ("[已遮蔽]", "[重复结果", "<persisted-output>", "tokens truncated", "截断", "已省略中间")
            ):
                continue
            source = first.setdefault((name, msg.get("success"), text), call)
            reference = f"[重复结果，全文见前面的工具调用 {source}]"
            if source != call and len(reference) < len(text):
                result[i] = {**msg, "content": reference}
                count += 1
        return TierOutcome(result, note=f"折叠 {count} 条相同结果，保留每个调用 ID") if count else TierOutcome.skip()


def register(registry):
    registry.register(RepeatTier())
