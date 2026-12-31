# -*- coding: utf-8 -*-
"""统一会话服务（ConversationService）核心行为单测。

覆盖：活动表状态机 / 事件订阅隔离 / 并行上限排队 / 同会话串行 / 冷却释放 / 停止与遗忘。
不依赖 Qt（纯逻辑），直接构造 ConversationService 实例。
"""
from __future__ import annotations

import pytest

from plugins.session_events import events as ev
from plugins.session_events.activity import ActivityState
from plugins.session_backend.core.conversation.runtime import RuntimePolicy
from plugins.session_backend.core.conversation.service import ConversationService


class _Clock:
    def __init__(self, t: float = 100.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def _make_service(*, policy: RuntimePolicy | None = None, clock: _Clock | None = None):
    dispatched: list[tuple] = []
    stopped: list[tuple] = []

    def dispatcher(session_id, req):
        dispatched.append((session_id, req.request_id, req.content))

    def stopper(session_id, request_id):
        stopped.append((session_id, request_id))

    svc = ConversationService(
        clock=clock or _Clock(),
        wall=lambda: 1000.0,
        policy=policy or RuntimePolicy(),
        dispatcher=dispatcher,
        stopper=stopper,
    )
    return svc, dispatched, stopped


def test_send_marks_running_and_finish_clears():
    svc, dispatched, _ = _make_service()
    rid = svc.send("s1", "hello", title="会话一", project="proj")
    row = svc.activity("s1")
    assert row is not None and row.state is ActivityState.RUNNING
    assert row.title == "会话一" and row.project == "proj"
    assert dispatched == [("s1", rid, "hello")]

    # 流式内容 / 工具事件不改变活动状态
    svc.publish("s1", ev.STREAM_CHUNK, {"text": "x"})
    svc.publish("s1", ev.TOOL_STARTED, {"call_id": "c1", "name": "read", "arguments": {}})
    assert svc.activity("s1").state is ActivityState.RUNNING

    svc.publish("s1", ev.RUN_FINISHED, {"ok": True})
    assert svc.activity("s1") is None
    assert svc.list_active() == []


def test_terminal_run_publishes_one_turn_ended_event(monkeypatch):
    from plugins.foundation.infra.ui_event_bus import UIEventBus

    bus = UIEventBus()
    monkeypatch.setattr(UIEventBus, "_instance", bus)
    events = []
    bus.subscribe("session:turn_ended", lambda payload: events.append(payload))
    svc, _, _ = _make_service()
    rid = svc.send("session-1", "hello")

    svc.publish("session-1", ev.RUN_FINISHED, {"ok": True, "request_id": rid})
    svc.publish("session-1", ev.RUN_FINISHED, {"ok": True, "request_id": rid})

    assert events == [
        {
            "session_id": "session-1",
            "turn_id": rid,
            "reason": "completed",
            "ok": True,
            "error": "",
        }
    ]


def test_dropped_or_stale_run_does_not_publish_turn_ended(monkeypatch):
    from plugins.foundation.infra.ui_event_bus import UIEventBus

    bus = UIEventBus()
    monkeypatch.setattr(UIEventBus, "_instance", bus)
    events = []
    bus.subscribe("session:turn_ended", lambda payload: events.append(payload))
    svc, _, _ = _make_service()
    rid = svc.send("session-1", "hello")

    svc.publish("session-1", ev.RUN_STOPPED, {"request_id": "old-turn"})
    svc.publish("session-1", ev.RUN_STOPPED, {"request_id": "queued-turn", "dropped": True})
    assert svc.snapshot("session-1")["request_id"] == rid
    assert events == []


def test_waiting_answer_roundtrip():
    svc, _, _ = _make_service()
    svc.send("s1", "hi")
    svc.publish("s1", ev.QUESTION_REQUESTED, {"question": "?"})
    assert svc.activity("s1").state is ActivityState.WAITING_ANSWER
    svc.publish("s1", ev.QUESTION_ANSWERED, {"answer": "a"})
    assert svc.activity("s1").state is ActivityState.RUNNING
    svc.publish("s1", ev.PERMISSION_REQUESTED, {"call_id": "c1", "name": "bash", "arguments": {}})
    assert svc.activity("s1").state is ActivityState.WAITING_ANSWER
    svc.publish("s1", ev.PERMISSION_DECIDED, {"call_id": "c1", "approved": True})
    assert svc.activity("s1").state is ActivityState.RUNNING
    svc.publish("s1", ev.RUN_FINISHED, {"ok": True})
    assert svc.activity("s1") is None


def test_error_retained_until_dismissed():
    svc, _, _ = _make_service()
    svc.send("s1", "hi")
    svc.publish("s1", ev.ERROR, {"message": "boom"})
    row = svc.activity("s1")
    assert row is not None and row.state is ActivityState.ERROR and row.error == "boom"
    assert [r.session_id for r in svc.list_active()] == ["s1"]
    assert svc.dismiss_error("s1") is True
    assert svc.activity("s1") is None
    assert svc.dismiss_error("s1") is False


def test_failed_run_finish_keeps_error():
    svc, _, _ = _make_service()
    svc.send("s1", "hi")
    svc.publish("s1", ev.RUN_FINISHED, {"ok": False, "error": "timeout"})
    row = svc.activity("s1")
    assert row is not None and row.state is ActivityState.ERROR and row.error == "timeout"

    # 新消息把 ERROR 行重新拉回 RUNNING
    svc.send("s1", "retry")
    assert svc.activity("s1").state is ActivityState.RUNNING


def test_parallel_cap_queues_extra_sessions():
    svc, dispatched, _ = _make_service(policy=RuntimePolicy(max_parallel_runs=2))
    svc.send("s1", "a")
    svc.send("s2", "b")
    svc.send("s3", "c")
    assert [d[0] for d in dispatched] == ["s1", "s2"]
    assert svc.activity("s3") is None  # 排队中，不算运行
    assert svc.pending_count("s3") == 1
    svc.publish("s1", ev.RUN_FINISHED, {"ok": True})
    assert [d[0] for d in dispatched] == ["s1", "s2", "s3"]
    assert svc.activity("s3").state is ActivityState.RUNNING


def test_same_session_serial_requests():
    svc, dispatched, _ = _make_service()
    svc.send("s1", "one")
    svc.send("s1", "two")
    assert len(dispatched) == 1
    assert svc.pending_count("s1") == 1
    svc.publish("s1", ev.RUN_FINISHED, {"ok": True})
    assert [d[2] for d in dispatched] == ["one", "two"]
    assert svc.activity("s1").state is ActivityState.RUNNING


def test_duplicate_request_id_is_idempotent():
    svc, dispatched, _ = _make_service()
    svc.send("s1", "one", request_id="r1")
    svc.send("s1", "one", request_id="r1")
    assert len(dispatched) == 1
    assert svc.pending_count("s1") == 0


def test_subscribe_isolated_and_unsubscribe():
    svc, _, _ = _make_service()
    got1: list[str] = []
    got2: list[str] = []
    sub1 = svc.subscribe("s1", lambda sid, e: got1.append(e["type"]))
    sub2 = svc.subscribe("s2", lambda sid, e: got2.append(e["type"]))
    svc.send("s1", "hi")
    svc.publish("s1", ev.STREAM_CHUNK, {"text": "a"})
    assert got1 == [ev.RUN_STARTED, ev.STREAM_CHUNK]
    assert got2 == []
    sub1.unsubscribe()
    sub1.unsubscribe()  # 幂等
    svc.publish("s1", ev.STREAM_CHUNK, {"text": "b"})
    assert got1 == [ev.RUN_STARTED, ev.STREAM_CHUNK]
    sub2.unsubscribe()
    svc.forget_session("s1")


def test_snapshot_seq_tracks_published_events():
    svc, _, _ = _make_service()
    assert svc.snapshot("s1")["seq"] == 0
    svc.send("s1", "hi")
    snap = svc.snapshot("s1")
    assert snap["seq"] == 1 and snap["running"] is True
    svc.publish("s1", ev.STREAM_CHUNK, {"text": "x"})
    assert svc.snapshot("s1")["seq"] == 2


def test_idle_runtime_released_after_ttl():
    clock = _Clock()
    svc, _, _ = _make_service(clock=clock, policy=RuntimePolicy(idle_ttl_s=30.0, max_runtimes=4))
    released: list[str] = []
    svc.add_release_hook(released.append)
    sub = svc.subscribe("s1", lambda sid, e: None)
    assert svc.runtime_alive("s1")
    assert svc.sweep(now=clock.t + 999) == []  # 有订阅者 → pinned
    sub.unsubscribe()
    assert svc.sweep(now=clock.t + 10) == []  # 未到 TTL
    assert svc.sweep(now=clock.t + 31) == ["s1"]  # 到期释放
    assert not svc.runtime_alive("s1")
    assert released == ["s1"]


def test_stop_clears_queue_and_removes_activity():
    svc, dispatched, stopped = _make_service()
    svc.send("s1", "one")
    svc.send("s1", "two")
    assert svc.stop("s1") is True
    assert stopped == [("s1", dispatched[0][1])]
    assert svc.activity("s1") is None
    assert svc.pending_count("s1") == 0
    assert svc.stop("s1") is False


def test_send_rejects_blank_content():
    svc, _, _ = _make_service()
    with pytest.raises(ValueError):
        svc.send("s1", "   ")
    with pytest.raises(ValueError):
        svc.send("", "x")


def test_forget_session_clears_all_state():
    svc, dispatched, _ = _make_service()
    svc.send("s1", "hi")
    svc.forget_session("s1")
    assert svc.activity("s1") is None
    assert svc.snapshot("s1")["seq"] == 0
    assert svc.pending_count("s1") == 0
    assert not svc.runtime_alive("s1")


def test_attach_and_detach_runner():
    svc, _, _ = _make_service()
    runner = object()
    svc.attach_runner("s1", runner)
    assert svc.runner_of("s1") is runner
    assert svc.runtime_alive("s1")
    assert svc.detach_runner("s1") is runner
    assert svc.runner_of("s1") is None
    assert not svc.runtime_alive("s1")


def test_detach_runner_keeps_pinned_runtime():
    svc, _, _ = _make_service()
    sub = svc.subscribe("s1", lambda sid, e: None)
    svc.attach_runner("s1", "R")
    assert svc.detach_runner("s1") == "R"
    assert svc.runtime_alive("s1")  # 仍有订阅者 → 运行时保活
    assert svc.runner_of("s1") is None
    sub.unsubscribe()


def test_default_policy_supports_32_parallel_runs():
    policy = RuntimePolicy()
    assert policy.max_parallel_runs == 32
    assert policy.max_runtimes == 32
    svc, dispatched, _ = _make_service()
    for i in range(33):
        svc.send(f"s{i}", f"hi-{i}")
    assert len(dispatched) == 32
    assert len(svc.list_active()) == 32
    assert svc.pending_count("s32") == 1
    assert svc.activity("s32") is None
    # 任一 run 结束 → 第 33 个自动派发
    svc.publish("s0", ev.RUN_FINISHED, {"ok": True})
    assert len(dispatched) == 33 and dispatched[-1][0] == "s32"
    assert svc.activity("s32") is not None


def test_followup_edit_withdraw_and_dispatch_are_atomic():
    svc, dispatches, stops = _make_service()
    first = svc.send("a", "initial")
    second = svc.send("a", "private-text", followup=True)
    third = svc.send("a", "remove", followup=True)
    assert svc.snapshot("a")["pending_turn_ids"] == [second, third]
    assert "private-text" not in str(svc.snapshot("a"))
    assert not svc.edit_followup("b", second, "wrong")
    assert not svc.edit_followup("a", first)
    assert svc.edit_followup("a", second, "edited")
    assert svc.edit_followup("a", third)
    svc.publish("a", ev.RUN_FINISHED, {"request_id": first, "ok": True})
    assert dispatches == [("a", first, "initial"), ("a", second, "edited")]
    assert svc.snapshot("a")["followup"]
    assert not svc.edit_followup("a", second)
    assert not stops


@pytest.mark.parametrize("event", [ev.RUN_FINISHED, ev.RUN_STOPPED])
def test_unsuccessful_turn_does_not_dispatch_followup(event):
    svc, dispatches, _ = _make_service()
    first = svc.send("a", "initial")
    svc.send("a", "followup", followup=True)
    other = svc.send("a", "independent")
    assert not svc.edit_followup("a", other)
    svc.publish("a", event, {"request_id": first, "ok": False})
    assert dispatches == [("a", first, "initial"), ("a", other, "independent")]
    assert not svc.snapshot("a")["pending_turn_ids"]


@pytest.mark.parametrize("sync_finish", [False, True])
def test_targeted_cancel_keeps_other_accepted_followups(sync_finish):
    svc, dispatches, stopped = _make_service()
    received = []
    svc.subscribe("a", lambda sid, event: received.append(event))
    first = svc.send("a", "initial")
    followup = svc.send("a", "other frontend message", followup=True)
    another = svc.send("a", "independent")
    withdrawn = svc.send("a", "cancel queued", followup=True)
    assert svc.cancel_request("a", withdrawn)
    if sync_finish:
        def stop(sid, rid):
            stopped.append((sid, rid))
            svc.publish(sid, ev.RUN_FINISHED, {"request_id": rid, "ok": True})
        svc.stopper = stop
    assert svc.cancel_request("a", first)
    assert stopped == [("a", first)]
    assert dispatches == [("a", first, "initial"), ("a", followup, "other frontend message")]
    assert svc.is_pending("a", followup) and svc.is_pending("a", another)
    assert svc.publish("a", ev.RUN_FINISHED, {"request_id": first, "ok": True})["stale"]
    svc.publish("a", ev.RUN_FINISHED, {"request_id": followup, "ok": True})
    assert dispatches[-1] == ("a", another, "independent")
    stopped_events = [e for e in received if e["type"] == ev.RUN_STOPPED]
    assert [(e["request_id"], bool(e.get("dropped"))) for e in stopped_events] == [(withdrawn, True), (first, False)]


def test_session_stop_still_clears_all_accepted_followups():
    svc, dispatches, stopped = _make_service()
    first = svc.send("a", "initial")
    followup = svc.send("a", "followup", followup=True)
    assert svc.stop("a")
    assert not svc.is_pending("a", followup)
    assert dispatches == [("a", first, "initial")]
    assert stopped == [("a", first)]


def test_activity_listener_cancelling_finished_request_cannot_release_next_run():
    svc, dispatched, stopped = _make_service()
    first = svc.send("s", "first")
    second = svc.send("s", "second")
    events = []
    svc.subscribe("s", lambda sid, event: events.append(event["type"]))
    svc.add_activity_listener(lambda sid, row: svc.cancel_request(sid, first) if row is None else None)
    svc.publish("s", ev.RUN_FINISHED, {"request_id": first, "ok": True})
    try:
        assert svc.snapshot("s")["request_id"] == svc.activity("s").request_id == second
        assert events == [ev.RUN_FINISHED, ev.RUN_STARTED]
        assert not stopped
        svc.send("s", "third")
        assert [item[-1] for item in dispatched] == ["first", "second"]
        assert svc.pending_count("s") == 1
    finally:
        svc.stop("s")
