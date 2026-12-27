"""桌面会话活动流，独立于允许插件发布消息的通用 UI 总线。"""

from collections import deque
from time import time
from uuid import uuid4

from ...dependencies import base_events

EV_CONVERSATION_ACTIVITY = "conversation.activity"

activity_bus = base_events.UIEventBus()
_recent = deque(maxlen=200)


def snapshot(limit=100):
    count = max(0, min(int(limit), _recent.maxlen))
    return [dict(item) for item in list(_recent)[-count:]] if count else []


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
    """只摘取常用目标和差异行数，避免把整个工具结果塞入活动栈。"""
    params = args[2] if len(args) > 2 and isinstance(args[2], dict) else {}
    target = next((params[key] for key in ("filePath", "file_path", "path", "command", "query")
                   if isinstance(params.get(key), str) and params[key]), "")
    text = f"正在调用 {name}" if kind == "tool_started" else f"{name} 已返回"
    if isinstance(params.get("command"), str) and params["command"]:
        text = "正在运行命令" if kind == "tool_started" else "已运行命令"
    elif isinstance(params.get("query"), str) and params["query"]:
        text = "正在搜索" if kind == "tool_started" else "已搜索"
    if target:
        text += f" · {target[:200]}"
    if kind == "tool_finished" and len(args) > 3:
        result = args[3]
        diff = result.get("diff") if isinstance(result, dict) else getattr(result, "diff", None)
        if isinstance(diff, str) and len(diff) <= 250_000:
            lines = diff.splitlines()
            added = sum(line.startswith("+") and not line.startswith("+++") for line in lines)
            removed = sum(line.startswith("-") and not line.startswith("---") for line in lines)
            if added or removed:
                text += f"  +{added} −{removed}"
    return text
