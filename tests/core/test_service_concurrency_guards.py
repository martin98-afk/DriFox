# -*- coding: utf-8 -*-
"""ConversationService 并发守卫回归：
- RUN_STOPPED 带 request_id 时校验匹配才清槽（迟到/串台事件不误清合法 run）；
- drop_pending 逐条发 dropped 终态事件，且不动同会话 running 的活动行/槽。
"""
from __future__ import annotations

from plugins.session_events import events as ev
from plugins.session_backend.core.conversation.runtime import RuntimePolicy
from plugins.session_backend.core.conversation.service import ConversationService


class _Clock:
    def __init__(self, t: float = 100.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def _make_service(policy=None):
    dispatched = []

    def dispatcher(session_id, req):
        dispatched.append((session_id, req.request_id, req.content))

    svc = ConversationService(
        clock=_Clock(), wall=lambda: 1000.0, policy=policy or RuntimePolicy(),
        dispatcher=dispatcher, stopper=lambda sid, rid: None,
    )
    return svc, dispatched


def test_run_stopped_with_mismatched_request_id_keeps_running_slot():
    svc, dispatched = _make_service()
    rid = svc.send("s1", "hi")
    assert svc.snapshot("s1")["running"] is True

    # 迟到/串台事件：request_id 不匹配 → 不得清当前合法 run 的槽
    svc.publish("s1", ev.RUN_STOPPED, {"request_id": "stale-other"})
    snap = svc.snapshot("s1")
    assert snap["running"] is True and snap["request_id"] == rid, "不匹配的 RUN_STOPPED 不得误清合法 run"
    assert svc.activity("s1") is not None

    # 匹配的终态：正常收口
    svc.publish("s1", ev.RUN_STOPPED, {"request_id": rid})
    assert svc.snapshot("s1")["running"] is False
    assert svc.activity("s1") is None


def test_drop_pending_emits_dropped_terminal_and_keeps_running_slot():
    svc, _ = _make_service(policy=RuntimePolicy(max_parallel_runs=1))
    rid_run = svc.send("s1", "first")
    rid_q = svc.send("s1", "second")  # 同会话串行 → 排队
    assert svc.snapshot("s1")["queued"] == 1

    events = []
    sub = svc.subscribe("s1", lambda sid, e: events.append(e))
    try:
        dropped = svc.drop_pending("s1")
        assert dropped == 1
        stopped = [e for e in events if e.get("type") == ev.RUN_STOPPED]
        assert stopped, "被丢弃的排队请求必须发终态事件（订阅端收口）"
        assert stopped[0].get("dropped") is True
        assert stopped[0].get("request_id") == rid_q
        # running 的槽与活动行不受影响
        snap = svc.snapshot("s1")
        assert snap["running"] is True and snap["request_id"] == rid_run
        assert svc.activity("s1") is not None
        assert svc.pending_count("s1") == 0
    finally:
        sub.unsubscribe()


def test_idle_refresh_keeps_current_session_and_refuses_active_requests():
    svc, dispatched = _make_service()
    sub = svc.subscribe("s1", lambda *_: None)
    try:
        first = svc.send("s1", "first")
        old_version = svc.session_version("s1")
        assert old_version is not None
        assert not svc.refresh_idle_session_version("s1")
        assert svc.session_version("s1") is old_version
        svc.publish("s1", ev.RUN_FINISHED, {"request_id": first, "ok": True})
        assert svc.refresh_idle_session_version("s1")
        assert svc.runtime_alive("s1") and svc.activity("s1") is None
        assert svc.session_version("s1") is not old_version
        assert not svc.refresh_idle_session_version("unowned")
        second = svc.send("s1", "second")
        assert [row[0] for row in dispatched] == ["s1", "s1"]
        svc.publish("s1", ev.RUN_FINISHED, {"request_id": second, "ok": True})
    finally:
        sub.unsubscribe()
