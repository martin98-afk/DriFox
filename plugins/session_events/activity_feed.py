"""桌面会话活动流，独立于允许插件发布消息的通用 UI 总线。"""

from collections import deque
from time import time
from uuid import uuid4

from .dependencies import base_events

EV_CONVERSATION_ACTIVITY = "conversation.activity"

activity_bus = base_events.UIEventBus()
_recent = deque(maxlen=200)


def public_event(row):
    """实时订阅和回放使用相同字段，每个消费者独占副本。"""
    fields = ("event_id", "window_id", "session_id", "title", "event_type", "summary", "call_id")
    event = {key: row[key] for key in fields if type(row.get(key)) is str}
    if type(row.get("timestamp")) in (float, int):
        event["timestamp"] = row["timestamp"]
    return event


def snapshot(limit=100):
    count = max(0, min(int(limit), _recent.maxlen))
    return [public_event(item) for item in list(_recent)[-count:]] if count else []


def publish(window_id, session, kind, summary="", call_id=""):
    if not window_id or not session or not session.session_id:
        return
    payload = dict(
        event_id=uuid4().hex,
        window_id=window_id,
        session_id=session.session_id,
        title=str(getattr(session, "name", "") or session.session_id)[:200],
        event_type=kind,
        summary=str(summary or "")[:2000],
        call_id=str(call_id or ""),
        timestamp=time(),
    )
    _recent.append(payload)
    activity_bus.publish(EV_CONVERSATION_ACTIVITY, **payload)


def tool_summary(kind, name, args):
    """仅展示动作和差异行数。命令、查询和路径可能包含内部上下文。"""
    params = args[2] if len(args) > 2 and isinstance(args[2], dict) else {}
    text = f"正在调用 {name}" if kind == "tool_started" else f"{name} 已返回"
    if isinstance(params.get("command"), str) and params["command"]:
        text = "正在运行命令" if kind == "tool_started" else "已运行命令"
    elif isinstance(params.get("query"), str) and params["query"]:
        text = "正在搜索" if kind == "tool_started" else "已搜索"
    if kind == "tool_finished" and len(args) > 3:
        result = args[3]
        diff = result.get("diff") if isinstance(result, dict) else getattr(result, "diff", None)
        if isinstance(diff, str) and len(diff) <= 250_000:
            # LF / CRLF 直接按行首计数。其它分隔符沿用 splitlines 的完整语义。
            if any(sep in diff for sep in "\v\f\x1c\x1d\x1e\x85\u2028\u2029") or (
                "\r" in diff and diff.count("\r") != diff.count("\r\n")
            ):
                diff = "\n".join(diff.splitlines())
            added = diff.startswith("+") - diff.startswith("+++") + diff.count("\n+") - diff.count("\n+++")
            removed = diff.startswith("-") - diff.startswith("---") + diff.count("\n-") - diff.count("\n---")
            if added or removed:
                text += f"  +{added} −{removed}"
    return text
