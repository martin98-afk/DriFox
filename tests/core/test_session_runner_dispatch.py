# -*- coding: utf-8 -*-
"""ConversationService runner 优先派发（P2b）。

SessionRuntime.runner 是会话级引擎句柄：send() 的派发优先走 ``runner.start(req)``，
stop()/forget_session() 优先走 ``runner.stop(request_id)``；无 runner 时回落到
构造服务时注入的 dispatcher/stopper（兼容旧路径）。
"""
from __future__ import annotations

from plugins.conversation_engine.core.conversation import events as ev
from plugins.conversation_engine.core.conversation.activity import ActivityState
from plugins.conversation_engine.core.conversation.runtime import RuntimePolicy
from plugins.conversation_engine.core.conversation.service import ConversationService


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
