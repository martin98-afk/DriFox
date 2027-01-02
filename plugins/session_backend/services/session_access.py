"""桌面会话能力的只读决策。以连接持有的会话为界，不借用其他窗口的运行状态。"""


def _selected(backend, sid):
    if sid != backend._ui_session_id:
        return False
    current = backend.session_manager.get_current_session()
    return current is not None and current.session_id == sid


def is_current(backend, sid):
    return bool(sid and backend.owns_session(sid) and _selected(backend, sid))


def active_allowed(backend, sid, action, request_id="", *, text=None):
    if not is_current(backend, sid):
        raise PermissionError("活动会话已切换")
    if action == "stop":
        snap = backend.session_snapshot(sid)
        return bool(request_id and request_id == snap.get("request_id") and snap.get("running"))
    if action == "send":
        if not isinstance(text, str) or not text.strip() or text.lstrip().startswith("/"):
            raise ValueError("仅支持普通聊天正文")
        return not backend.session_removal_busy(sid)
    if action == "current":
        return True
    raise ValueError("未知会话操作")


def lifecycle_status(backend, sid):
    if not sid or not backend.owns_session(sid):
        return None
    return {"current": _selected(backend, sid), "busy": backend._internal_delivery_is_busy(sid)}


def navigation_record(sid, *, mode, history=None):
    """同步切换与延迟准备共用目标核对，重开时优先使用索引，避免缓存消息。"""
    if not isinstance(sid, str) or not sid.strip():
        return None
    if history is None:
        from ..dependencies import shared_history

        history = shared_history()
    if mode == "display":
        prepare = getattr(history, "prepare_session_open", None)
        record = prepare(sid) if callable(prepare) else history.get_session_by_session_id(sid, cache_messages=False)
    elif mode == "reopen":
        record = history.peek_session_record(sid)
        if record is None:
            record = history.get_session_by_session_id(sid, cache_messages=False)
    elif mode == "select":
        record = history.get_session_by_session_id(sid)
    else:
        raise ValueError("未知导航方式")
    return record if isinstance(record, dict) and record.get("session_id") == sid else None
