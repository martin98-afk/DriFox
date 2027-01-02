"""窗口动作调度。队列保留在接收 Worker 通知的进程，视图只接受就绪动作。"""

from contextlib import ExitStack

from .connection import actions, activity


def subscribe(wid, ready, spawn, leave, owns):
    """队列和即时事件共用订阅期限。只有离队消息允许按后台会话寻址。"""
    if not wid:
        raise ValueError("缺少窗口标识")

    def enqueued(target):
        if target == wid:
            ready(target)

    def launch(target, payload):
        return target == wid and spawn(target, dict(payload or {}))

    def departing(target, payload):
        return bool(target and (target == wid or owns(target)) and leave(target))

    with ExitStack() as stack:
        actions.add_enqueue_observer(enqueued)
        stack.callback(actions.remove_enqueue_observer, enqueued)
        for name, callback in (("team_spawn", launch), ("team_leave", departing)):
            actions.register_immediate_handler(name, callback)
            stack.callback(actions.unregister_immediate_handler, name, callback)
        return stack.pop_all().close


def pending(wid, sid=None):
    """只查询是否存在动作，空闲续发还要等待不带目标的旧式指令。"""
    return bool(wid) and any(
        sid is None or item["payload"].get("expected_session_id") in (None, "", sid)
        for item in actions.get_action_queue().peek(wid)
    )


def dispatch(wid, current, handlers, *, busy, running):
    """当前视图繁忙不阻挡其它会话。交接须等来源会话的最后一轮完成。"""
    if not wid:
        return 0
    queue = actions.get_action_queue()
    items = queue.peek(wid)
    if not items:
        return 0
    blocked = {
        sid for item in items
        if item["action"] == "handoff"
        and (sid := item["payload"].get("expected_session_id"))
        and running(sid)
    }
    if busy():
        blocked.update(("", current or ""))
    return queue.drain(wid, handlers, blocked=blocked)


def discard(wid, sid, current):
    if wid and sid:
        actions.get_action_queue().clear_for_session(wid, sid, include_unbound=sid == current)


def release(wid):
    if wid:
        actions.get_action_queue().clear(wid)


def continued(wid, previous, target, *, handoff):
    if not handoff and previous and target and previous != target:
        return actions.get_action_queue().rebase_expected_session(wid, previous, target)
    return 0


def interrupt(expected, current, owns):
    """只有当前会话使用视图停止流程，其它会话按归属直接停止执行。"""
    if not expected or expected == current:
        return True
    if owns(expected):
        snap = activity("snapshot")(expected) or {}
        if snap.get("running") or snap.get("queued"):
            activity("stop")(expected)
    return False


def queue_view_v1(entries, sid, *, message_id=None):
    """同步内存投影，只返回同一快照的位置，不复制正文、附件或配置。"""
    positions = [
        i for i, entry in enumerate(entries)
        if (entry.get("session_id") or "") == sid
        and (message_id is None or entry.get("id") == message_id)
    ] if type(sid) is str else []
    return {"version": 1, "session_id": sid, "positions": positions}


def take_draft_v1(entries, sid, current, *, background):
    """仅消费目标会话的未提交草稿。回执仍在途或失败待编辑时不越过或重发。"""
    if not sid or background != (sid != current):
        return None
    positions = queue_view_v1(entries, sid)["positions"]
    if not positions or any(entries[i].get("state") for i in positions):
        return None
    index = positions[0]
    return {"version": 1, "index": index, "entry": entries.pop(index)}


def discard_drafts_v1(entries, sid):
    positions = queue_view_v1(entries, sid)["positions"]
    for index in reversed(positions):
        del entries[index]
    return {"version": 1, "removed": len(positions)}


def followup(sid, current, entries, *, streaming, running):
    """仅未交给服务的草稿才由前端继续。已经排队、失败待编辑、等待首条回执均不重发。"""
    if not sid:
        return ""
    own = [entries[i] for i in queue_view_v1(entries, sid)["positions"]]
    if not own:
        return "notify" if current == sid and not streaming else ""
    if any(entry.get("state") for entry in own) or running(sid):
        return ""
    return "visible" if current == sid else "background"


def finished(seq, snapshot):
    return snapshot.get("seq") == seq and not snapshot.get("running") and not snapshot.get("queued")


def receipt(sid, event, entries):
    if not sid or not event.get("request_id"):
        return False
    for entry in entries:
        if entry.get("session_id") == sid and entry.get("id") == event["request_id"]:
            if event.get("followup_accepted"):
                entries.remove(entry)
            else:
                entry["state"] = "failed"
            return True
    return False


def busy_route(behavior, hook, request_id, *, worker_busy, submitting, running):
    """已绑定的续发必须让服务检查前轮结果，未绑定时复核实际执行槽。"""
    queue = behavior == "queue" or hook == "TeamMail"
    if not ((queue and request_id) or worker_busy() or submitting() or running()):
        return "new"
    return "queue" if queue else "interject"


def resolve(name):
    from .capabilities import composer

    return {
        "compose": composer.compose,
        "multimodal": composer.multimodal,
        "queued_input": composer.queued_input,
        "queue_payload": composer.queue_payload,
        "edit_draft": composer.edit_draft,
        "queue_view_v1": queue_view_v1,
        "take_draft_v1": take_draft_v1,
        "discard_drafts_v1": discard_drafts_v1,
        "busy_route": busy_route,
        "followup": followup, "finished": finished, "receipt": receipt,
        "subscribe": subscribe, "pending": pending, "dispatch": dispatch,
        "discard": discard, "release": release, "continued": continued, "interrupt": interrupt,
    }[name]
