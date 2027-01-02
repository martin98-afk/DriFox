"""统一事件投影。保持用户决定与原请求对应，过期回执不能关闭新一轮的卡片。"""

from . import events as ev

SESSION_REMOVED = ev.SESSION_REMOVED
_REQUESTS = {ev.PERMISSION_REQUESTED: "permission", ev.QUESTION_REQUESTED: "question"}
_RESOLVED = {ev.PERMISSION_DECIDED: "permission", ev.QUESTION_ANSWERED: "question"}


def interaction(kind):
    return _REQUESTS.get(kind, "")


def routing(kind):
    if kind in _REQUESTS:
        return "permission_approval_requested" if _REQUESTS[kind] == "permission" else "question_asked"
    if kind in _RESOLVED:
        return "dismiss_" + _RESOLVED[kind]
    if kind in (ev.ERROR, ev.RUN_FINISHED, ev.RUN_STOPPED):
        return "terminal"
    return ""


def accepts_receipt(event, current, pending):
    if not current or (event.get("call_id") and event["call_id"] != current):
        return False
    return not event.get("seq") or pending.get("seq", 0) <= event["seq"]


def terminal(kind, event, snapshot, runner_busy):
    request_id = str(event.get("request_id") or "")
    current = str(snapshot.get("request_id") or "")
    if request_id and current and request_id != current:
        return None
    if "running" in snapshot:
        if snapshot.get("running") or snapshot.get("queued"):
            return None
    elif runner_busy():
        return None
    if kind == ev.ERROR or (kind == ev.RUN_FINISHED and event.get("ok") is False):
        return {"error": str(event.get("message") or event.get("error") or "会话运行失败")}
    if kind == ev.RUN_FINISHED and not event.get("background_view"):
        return {"finish": True}
    return {"idle": True}
