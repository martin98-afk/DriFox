"""从已压缩区间的显式任务记录中整理状态，复用摘要的原有预算。"""

import re

from app.plugins.contracts.context_policy import CACHE_PRESERVE, STAGE_SEND, STAGE_UI, TierOutcome
from app.plugins.sdk import count_messages_tokens

_FIELD = re.compile(
    r"^\s*(?:[-*]\s*)?(目标|任务目标|已确认|已决定|决策|待办|未完成|已完成|取消|goal|decision|todo|done)\s*[:：]\s*(.+)",
    re.I,
)
_CHECKBOX = re.compile(r"^\s*[-*]\s*\[([ xX])\]\s*(.+)")
_STATEMENT = re.compile(r"^\s*(目标是|我希望|我决定|我确认|还需要|还要|已完成)\s*(.+)")
_TITLE = "【历史任务记录，仅供参考，以最新要求为准】"


def _extract(messages):
    goal = decision = ""
    pending = {}
    for msg in messages:
        if msg.get("role") not in ("user", "assistant") or msg.get("_hook_event") or msg.get("_compaction_summary"):
            continue
        content = msg.get("content")
        if not isinstance(content, str):
            continue
        fenced = False
        for line in content.splitlines():
            if line.lstrip().startswith(("\x60\x60\x60", "~~~")):
                fenced = not fenced
            if fenced:
                continue
            if match := _CHECKBOX.match(line):
                key, value = ("待办" if match[1] == " " else "已完成"), match[2].strip()
            elif match := _FIELD.match(line) or _STATEMENT.match(line):
                key, value = match[1].lower(), match[2].strip()
            else:
                continue
            if key in ("目标", "任务目标", "goal", "目标是", "我希望") and msg["role"] == "user":
                goal = value
            elif key in ("已确认", "决策", "已决定", "decision", "我决定", "我确认") and msg["role"] == "user":
                decision = value
            elif key in ("待办", "未完成", "todo", "还需要", "还要"):
                pending[value] = None
            elif key in ("已完成", "取消", "done"):
                pending.pop(value, None)
    return [
        f"{key}：{value}"
        for key, value in (("目标", goal), ("用户确认", decision), ("待办", "、".join(pending)))
        if value
    ]


class TaskStateTier:
    id = "task_state"
    label = "历史任务状态整理"
    description = "在会话压缩摘要中优先保留明确标注的目标、用户确认的决策和待办。需启用历史压缩并达到压缩线。"
    cache_note = "跟随历史压缩更新摘要。复用同一检查点时，追加消息保持前缀稳定。"
    order = 35
    pipeline_phase = 1
    default_enabled = False
    requires_history = True
    stages = frozenset({STAGE_SEND, STAGE_UI})
    cache_impact = CACHE_PRESERVE
    per_message = True
    preview_safe = True

    @staticmethod
    def preview_sample(stage):
        return {
            "context_limit": 8192,
            "messages": [
                {"role": "user", "content": "目标：迁移搜索服务\n已确认：保留旧接口\n待办：补回归测试"},
                {"role": "assistant", "content": "旧版本调用记录与排查经过。" * 1300},
                {"role": "user", "content": "继续处理。"},
            ],
        }

    def should_apply(self, view):
        return bool(view.history_before_compaction and view.compaction_cache.get("summary_message"))

    def apply(self, view):
        cache = view.compaction_cache
        cutoff = cache.get("cutoff_index", 0)
        if not 0 < cutoff <= len(view.history_before_compaction):
            return TierOutcome.skip()
        state = _extract(view.history_before_compaction[:cutoff])
        if not state:
            return TierOutcome.skip()
        for index, msg in enumerate(view.messages):
            if not msg.get("_compaction_summary") or msg != cache["summary_message"]:
                continue
            body = msg["content"]
            if body.startswith(_TITLE):
                return TierOutcome.skip()
            header = "\n".join([_TITLE, *state]) + "\n"
            budget = count_messages_tokens([msg])
            # 压缩插件已从原文保留的部分不可再次从中间剪断，避免丢失否定词或最新更正。
            protected = msg.get("_excerpt_length", 0)
            end = len(body) - msg.get("_evidence_length", 0)
            prefix, body, evidence = body[:protected], body[protected:end], body[end:]
            lo, hi = 0, len(body)
            best = None
            while lo <= hi:
                mid = (lo + hi) // 2
                tail = mid // 2
                excerpt = body[: mid - tail] + "…" + body[len(body) - tail :]
                candidate = {**msg, "content": header + prefix + excerpt + evidence,
                             "_excerpt_length": len(header) + len(prefix)}
                if count_messages_tokens([candidate]) <= budget:
                    best = candidate
                    lo = mid + 1
                else:
                    hi = mid - 1
            if best is None:
                return TierOutcome.skip()
            result = list(view.messages)
            result[index] = best
            return TierOutcome(result, note=f"在原摘要预算内保留 {len(state)} 类任务信息")
        return TierOutcome.skip()


def register(registry):
    registry.register(TaskStateTier())
