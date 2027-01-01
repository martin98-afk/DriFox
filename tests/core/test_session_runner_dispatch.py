# -*- coding: utf-8 -*-
"""ConversationService runner 优先派发（P2b）。

SessionRuntime.runner 是会话级引擎句柄：send() 的派发优先走 ``runner.start(req)``，
stop()/forget_session() 优先走 ``runner.stop(request_id)``；无 runner 时回落到
构造服务时注入的 dispatcher/stopper（兼容旧路径）。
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


class _FakeRunner:
    """最小会话 runner：记录 start/stop 调用，可注入失败行为。"""

    def __init__(self) -> None:
        self.started: list[tuple[str, str, str, dict]] = []
        self.stopped: list[str] = []
        self.exclusive_request_id = ""
        self.start_result = True
        self.start_error: Exception | None = None

    def start(self, req) -> bool:
        self.started.append((req.session_id, req.request_id, req.content, dict(req.extra)))
        if self.start_error is not None:
            raise self.start_error
        return self.start_result

    def stop(self, request_id: str = "") -> bool:
        self.stopped.append(request_id)
        return True


def _make_service(*, policy: RuntimePolicy | None = None):
    dispatched: list[tuple[str, str, str]] = []
    stopped: list[tuple[str, str]] = []

    def dispatcher(session_id, req):
        dispatched.append((session_id, req.request_id, req.content))

    def stopper(session_id, request_id):
        stopped.append((session_id, request_id))

    svc = ConversationService(
        clock=_Clock(),
        wall=lambda: 1000.0,
        policy=policy or RuntimePolicy(),
        dispatcher=dispatcher,
        stopper=stopper,
    )
    return svc, dispatched, stopped


def test_send_prefers_runner_over_fallback_dispatcher():
    svc, dispatched, _ = _make_service()
    runner = _FakeRunner()
    svc.attach_runner("s1", runner)

    rid = svc.send("s1", "hello", extra_flag="x")

    assert runner.started == [("s1", rid, "hello", {"extra_flag": "x"})]
    assert dispatched == []
    row = svc.activity("s1")
    assert row is not None and row.state is ActivityState.RUNNING
    assert row.request_id == rid


@pytest.mark.parametrize("kind", ["runner", "dispatcher", "rejected", "detached"])
def test_synchronous_queue_drain_does_not_reenter_or_strand_requests(kind):
    """同步完成或拒绝会立即腾出执行槽，大量积压不能按队长消耗 Python 栈。"""
    service = ConversationService(policy=RuntimePolicy(max_parallel_runs=1))
    started, ended = [], []
    depth = peak = 0

    def start(request):
        nonlocal depth, peak
        depth += 1
        peak = max(peak, depth)
        try:
            started.append(request.request_id)
            if request.request_id == "head":
                return True
            if kind == "rejected":
                return False
            service.publish("s", ev.RUN_FINISHED, {"request_id": request.request_id})
            return True
        finally:
            depth -= 1

    def receive(sid, event):
        if event["type"] == ev.RUN_FINISHED:
            ended.append((event["request_id"], event.get("ok", True)))

    if kind == "dispatcher":

        def dispatch(sid, request):
            start(request)

        service.dispatcher = dispatch
    else:

        class SynchronousRunner(_FakeRunner):
            def start(self, req):
                return start(req)

        service.attach_runner("s", SynchronousRunner())
    service.subscribe("s", receive)
    try:
        service.send("s", "等待", request_id="head")
        ids = [str(index) for index in range(600)]
        for rid in ids:
            service.send("s", rid, request_id=rid)
        if kind == "detached":
            service.detach_runner("s")
        service.publish("s", ev.RUN_FINISHED, {"request_id": "head"})
        assert service.pending_count("s") == 0 and not service.snapshot("s")["running"]
        assert started == (["head"] if kind == "detached" else ["head", *ids])
        assert ended == [("head", True), *((rid, kind in ("runner", "dispatcher")) for rid in ids)]
        assert peak == 1
    finally:
        service.forget_session("s")


def test_runner_can_start_an_independent_session_before_returning():
    service = ConversationService()
    order = []

    def dispatch(sid, request):
        order.append(sid)
        if sid == "parent":
            service.send("child", "独立会话")
            order.append("return")
        service.publish(sid, ev.RUN_FINISHED, {"request_id": request.request_id})

    service.dispatcher = dispatch
    service.send("parent", "主会话")
    assert order == ["parent", "child", "return"]


def test_runner_start_false_marks_error_and_frees_slot():
    svc, dispatched, _ = _make_service(policy=RuntimePolicy(max_parallel_runs=1))
    runner = _FakeRunner()
    runner.start_result = False
    svc.attach_runner("s1", runner)

    rid = svc.send("s1", "hello")

    row = svc.activity("s1")
    assert row is not None and row.state is ActivityState.ERROR and row.error == "派发失败"
    assert row.request_id == rid
    assert dispatched == []

    # 并行槽位已释放：后续会话的请求仍能派发
    other = _FakeRunner()
    svc.attach_runner("s2", other)
    svc.send("s2", "next")
    assert other.started and other.started[0][0] == "s2"


def test_runner_start_exception_isolated():
    svc, _, _ = _make_service()
    runner = _FakeRunner()
    runner.start_error = RuntimeError("engine boom")
    svc.attach_runner("s1", runner)

    svc.send("s1", "hello")  # 不得抛异常

    row = svc.activity("s1")
    assert row is not None and row.state is ActivityState.ERROR
    assert row.error == "派发失败"


def test_stop_prefers_runner_stop():
    svc, _, stopped = _make_service()
    runner = _FakeRunner()
    svc.attach_runner("s1", runner)

    rid = svc.send("s1", "hello")
    assert svc.stop("s1") is True

    assert runner.stopped == [rid]
    assert stopped == []
    assert svc.activity("s1") is None


def test_forget_session_stops_runner_and_releases_runtime():
    svc, _, stopped = _make_service()
    runner = _FakeRunner()
    released: list[str] = []
    svc.add_release_hook(released.append)
    svc.attach_runner("s1", runner)

    rid = svc.send("s1", "hello")
    svc.forget_session("s1")

    assert runner.stopped == [rid]
    assert stopped == []
    assert svc.activity("s1") is None
    assert svc.runner_of("s1") is None
    assert released == ["s1"]


def test_parallel_runs_on_distinct_runners():
    svc, _, _ = _make_service(policy=RuntimePolicy(max_parallel_runs=2))
    runner_a, runner_b = _FakeRunner(), _FakeRunner()
    svc.attach_runner("a", runner_a)
    svc.attach_runner("b", runner_b)

    svc.send("a", "one")
    svc.send("b", "two")

    assert [r[0] for r in runner_a.started] == ["a"]
    assert [r[0] for r in runner_b.started] == ["b"]

    svc.stop("a")
    assert runner_a.stopped and not runner_b.stopped
    assert svc.activity("b").state is ActivityState.RUNNING


def test_detached_runner_falls_back_to_dispatcher():
    svc, dispatched, stopped = _make_service()
    runner = _FakeRunner()
    svc.attach_runner("s1", runner)
    svc.detach_runner("s1")

    rid = svc.send("s1", "hello")

    assert dispatched == [("s1", rid, "hello")]
    assert runner.started == []
    assert svc.stop("s1") is True
    assert stopped == [("s1", rid)]


def test_publish_still_finishes_run_started_by_runner():
    svc, _, _ = _make_service()
    runner = _FakeRunner()
    svc.attach_runner("s1", runner)
    svc.send("s1", "hello")

    svc.publish("s1", ev.RUN_FINISHED, {"ok": True})
    assert svc.activity("s1") is None
    assert svc.snapshot("s1")["running"] is False

def test_api_runner_rejects_competing_sources_until_own_terminal():
    svc, _, _ = _make_service()
    api, ui, other = _FakeRunner(), _FakeRunner(), _FakeRunner()
    api.exclusive_request_id = "api"
    assert svc.attach_runner("first", ui)
    assert not svc.attach_runner("first", api)
    assert svc.runner_of("first") is ui
    assert svc.attach_runner("second", api)
    assert svc.send("second", "api-turn", request_id="api", expected_runner=api) == "api"
    assert not svc.attach_runner("second", ui)
    with pytest.raises(RuntimeError, match="独占"):
        svc.send("second", "wrong-owner", request_id="ui", expected_runner=ui)
    assert not svc.cancel_request("second", "ui")
    assert svc.attach_runner("third", other)
    svc.send("third", "other-session")
    assert other.started and api.started[0][2] == "api-turn"
    svc.publish("second", ev.RUN_FINISHED, {"ok": True, "request_id": "api"})
    assert api.exclusive_request_id == ""
    # 终态之后 API runner 仍可能挂接；旧 owner 必须先重新接管，不能向其派发。
    with pytest.raises(RuntimeError, match="归属已变化"):
        svc.send("second", "stale-owner", request_id="ui", expected_runner=ui)
    assert len(api.started) == 1 and not ui.started
    assert svc.attach_runner("second", ui)
    svc.send("second", "after-api", request_id="ui", expected_runner=ui)
    assert not svc.cancel_request("second", "api")
    assert ui.started[0][1:3] == ("ui", "after-api")
    assert not ui.stopped and not other.stopped


@pytest.mark.parametrize("operation", ["cancel", "withdraw", "drop", "stop"])
def test_api_runner_releases_exclusivity_on_queued_cancel(operation):
    svc, _, _ = _make_service(policy=RuntimePolicy(max_parallel_runs=1))
    api, ui = _FakeRunner(), _FakeRunner()
    api.exclusive_request_id = "api"
    assert svc.attach_runner("first", ui)
    svc.send("first", "busy")
    assert svc.attach_runner("second", api)
    svc.send("second", "queued", request_id="api", expected_runner=api, followup=operation == "withdraw")
    assert svc.pending_count("second") == 1 and not api.started
    if operation == "withdraw":
        assert svc.edit_followup("second", "api", "修改内容")
        assert api.exclusive_request_id == "api"
        assert svc.edit_followup("second", "api")
    elif operation == "drop":
        assert svc.drop_pending("second") == 1
    elif operation == "stop":
        assert svc.stop("second")
    else:
        assert svc.cancel_request("second", "api")
    assert not api.exclusive_request_id
    assert not svc.is_pending("second", "api")
    next_runner = _FakeRunner()
    assert svc.attach_runner("second", next_runner)
    assert svc.send("second", "下一条", request_id="next", expected_runner=next_runner)
    svc.publish("first", ev.RUN_FINISHED, {"ok": True})
    assert not api.started
    assert next_runner.started[0][1:3] == ("next", "下一条")
    svc.publish("second", ev.RUN_FINISHED, {"ok": True, "request_id": "next"})
