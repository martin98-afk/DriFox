"""Versioned, session-bound team inbox operations. No mail bodies or manager handles cross the boundary."""


def _current(backend, sid):
    if not isinstance(sid, str) or not sid or sid != backend._ui_session_id or not backend.owns_session(sid):
        raise PermissionError("会话已切换")
    if getattr(backend.get_current_session(), "session_id", None) != sid:
        raise PermissionError("会话已切换")


def activity(backend, sid, run_id, state):
    from ..dependencies import teams

    _current(backend, sid)
    receipt = {"version": 1, "session_id": sid, "applied": False}
    if not isinstance(run_id, str) or state not in ("thinking", "streaming", "question", "idle"):
        return receipt
    manager = teams()
    if manager.is_team_member(sid) and (manager.get_member_run_id(sid) or "") == run_id:
        manager.set_member_runtime_status(sid, "idle" if state == "idle" else "busy")
        receipt["applied"] = True
    return receipt


def _status(backend, sid):
    from ..dependencies import teams

    _current(backend, sid)
    manager = teams()
    member = manager.is_team_member(sid)
    run = (manager.get_member_run_id(sid) or "") if member else ""
    state = backend._service_instance().snapshot(sid)
    busy = bool(state.get("running") or state.get("queued") or state.get("pending"))
    blocked = member and sid in backend.team_delivery_failures()
    return manager, member, {
        "version": 1,
        "session_id": sid,
        "run_id": run,
        "blocked": bool(blocked),
        "queued": state["queued"],
        "busy": busy,
    }


def inbox(backend, sid):
    manager, member, snapshot = _status(backend, sid)
    return {
        **snapshot,
        "pending": len(manager.get_pending_tasks(sid)) if member else 0,
        "running": len(manager.get_running_tasks(sid)) if member else 0,
    }


def retry(backend, sid, run_id):
    _, _, snapshot = _status(backend, sid)
    if run_id != snapshot["run_id"] or snapshot["busy"]:
        action = "stale"
    elif snapshot["blocked"]:
        action = "retry" if backend.retry_team_delivery(sid) else "stale"
    else:
        action = "continue"
    return {"version": 1, "session_id": sid, "action": action}
