"""执行过程中的上下文处理行。正文只展示经过校验的模型名、数字、固定文案、交接正文与模型摘要正文。"""

from html import escape

from ...dependencies import context_activity

_DETAILS = {
    "running": "正在整理较早的对话，等待模型返回摘要。",
    "model": "已采用模型摘要。可从会话的上下文处理记录查看最近一次摘要。",
    "local": "本次使用本地摘录，未使用模型摘要。",
    "fallback": "本地摘录可能遗漏部分细节，原始对话仍保留在会话中。",
    "window": "按预算保留近期消息和当前输入。",
    "tools": "工具输出已按预算缩短，原始结果请在工具记录中核对。",
    "handoff": "已收到上一会话的工作记录。可在历史面板回查原始对话。",
    "interrupted": "未确认本次压缩结果。",
}


def render_activity(item: object) -> str:
    event = context_activity.clean_activity(item)
    if not event:
        return ""
    kind = event["kind"]
    warning = kind in ("fallback", "interrupted", "verification")
    icon = "!" if warning else {"handoff": "↪", "running": "…"}.get(kind, "✓")
    if kind == "verification":
        from ...dependencies import delivery_evidence

        detail = escape("".join(delivery_evidence.DELIVERY_REASONS[s] + "。" for s in event["reasons"]))
    else:
        detail = _DETAILS[kind]
    body_class = ""
    if kind in ("handoff", "model") and event.get("content"):
        detail = escape(event["content"])
        body_class = ' class="dfx-activity-doc"'
    else:
        if event.get("messages"):
            detail = f"涉及 {event['messages']} 条历史消息。" + detail
        if event.get("trigger"):
            detail = context_activity.TRIGGER_DETAILS[event["trigger"]] + detail
        if "before" in event:
            detail += "箭头前后为历史用量估算值，圆环显示当前请求占用。"
    return (
        f'<details class="dfx-context-activity" data-state="{kind}">'
        f'<summary><span aria-hidden="true">{icon}</span>{escape(context_activity.activity_label(event))}</summary>'
        f"<div{body_class}>{detail}</div></details>"
    )
