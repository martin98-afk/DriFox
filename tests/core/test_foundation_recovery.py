"""模拟应用状态文件故障与后台任务异常，避免接触真实前端。"""

import json
from types import SimpleNamespace
import pytest

from plugins.foundation.infra import dispatch
from plugins.foundation.infra.deferred_task_queue import DeferredTaskQueue
from plugins.foundation.utils import app_state as state
from tests.core.test_deferred_wakeups import clock as clock


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(state, "get_app_data_dir", lambda: tmp_path)
    for name, value in (("_cache", None), ("_pending", {}), ("_version", None), ("_submit", None)):
        monkeypatch.setattr(state, name, value)
    path = state._state_file()
    path.parent.mkdir()
    return path


def test_first_read_error_keeps_pending_keys(data):
    data.write_bytes(b"{broken")
    state.set("pinned", ["a"], save=False)
    assert state.get("pinned") == ["a"]
    data.write_bytes(b'{"existing": 1}')
    state.set("tab", "demo")
    assert json.loads(data.read_bytes()) == {"pinned": ["a"], "tab": "demo", "existing": 1}


def test_pending_on_io_error_survives_retry(data, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(state, "_read", lambda _: (_ for _ in ()).throw(OSError("busy")))
        with pytest.raises(OSError):
            state.set("first", 1)
    state.set("other", 2)
    assert json.loads(data.read_bytes()) == {"first": 1, "other": 2}


def test_state_missing_after_own_commit_cannot_resurrect_stale_cache(data):
    state.set("obsolete", True)
    data.unlink()
    assert state.get("obsolete") is None


def test_state_bool_and_number_are_different(data):
    state.set("visible", 1)
    state.set("visible", True)
    assert json.loads(data.read_bytes())["visible"] is True


def test_failed_worker_launch_can_wait_and_restart(monkeypatch):
    done = []
    worker = dispatch.Worker()
    worker.run = lambda: done.append(True)
    with monkeypatch.context() as m:

        def fail(_):
            raise RuntimeError("no threads")

        m.setattr(dispatch.threading.Thread, "start", fail)
        with pytest.raises(RuntimeError):
            worker.start()
    assert worker.wait(50)
    assert not worker.isRunning() and not worker.isFinished()
    worker.start()
    assert worker.wait(2000) and done == [True]


def test_worker_constructor_failure_is_recoverable(monkeypatch):
    worker = dispatch.Worker()

    def fail(**kw):
        raise RuntimeError("no threads")

    monkeypatch.setattr(dispatch, "threading", SimpleNamespace(Thread=fail))
    with pytest.raises(RuntimeError):
        worker.start()
    assert not worker.isRunning()


def test_repeatable_deferred_task_can_be_registered_again(clock):
    ran = []
    q = DeferredTaskQueue()
    q.register("refresh", lambda: ran.append(1), once=False)
    q.start()
    clock()
    clock()
    q.register("refresh", lambda: ran.append(2), once=False)
    clock()
    assert ran == [1, 2]


@pytest.mark.parametrize("priority", ["idle", "critical"])
def test_barrier_after_first_ready_idle_opportunity(clock, priority):
    ran = []
    q = DeferredTaskQueue()
    q.register("gate", lambda: ran.append("gate"), priority=priority).set_barrier("gate")
    q.register("idle", lambda: ran.append("idle"))
    q.register("critical", lambda: ran.append("critical"), priority="critical")
    q.start()
    clock()
    assert ran == ["critical", "idle"]
    clock()
    assert ran == ["critical", "idle", "gate"]


@pytest.mark.parametrize("fail_at", ["post", "schedule"])
def test_failed_dispatcher_handover_retries_once(fail_at):
    loop = dispatch.MainLoop()
    seen, queued = [], []
    loop.post(lambda: seen.append("first"))
    loop.post(lambda: seen.append("second"))
    loop.later(0, lambda: seen.append("timer"))

    def submit(callback):
        queued.append(callback)
        if fail_at == "post" and len(queued) == 2:
            raise RuntimeError("failed")

    def schedule(delay, callback):
        queued.append(callback)
        raise RuntimeError("failed")

    with pytest.raises(RuntimeError):
        loop.attach(SimpleNamespace(post=submit, schedule=schedule))
    assert loop._adapter is None
    assert loop.wait(lambda: len(seen) == 3, 500)
    for callback in queued:
        callback()
    assert seen == ["first", "second", "timer"]


def test_wait_hands_over_when_frontend_attaches_in_callback():
    loop = dispatch.MainLoop()
    queued, seen = [], []

    def wait(ready, timeout):
        assert 0 < timeout <= 500
        while queued:
            queued.pop(0)()
        return ready()

    adapter = SimpleNamespace(post=queued.append, wait=wait)
    loop.post(lambda: loop.attach(adapter))
    loop.post(lambda: seen.append("delivered"))
    assert loop.wait(lambda: bool(seen), 500)
    assert seen == ["delivered"]


def test_idle_barrier_yields_before_another_idle(clock):
    ran = []
    q = DeferredTaskQueue()
    q.register("a", lambda: ran.append("a"))
    q.register("gate", lambda: ran.append("gate")).set_barrier("gate")
    q.register("b", lambda: ran.append("b"))
    q.start()
    clock()
    clock()
    assert ran == ["a", "gate"]
    clock()
    assert ran == ["a", "gate", "b"]


def test_ui_listener_without_weakref_can_unsubscribe():
    from plugins.foundation.infra.ui_event_bus import UIEventBus

    seen = []

    class Listener:
        __slots__ = ()

        def receive(self, payload):
            seen.append(payload["n"])

    receiver = Listener()
    bus = UIEventBus()
    bus.subscribe("evt", receiver.receive, "demo")
    bus.publish("evt", n=1)
    bus.unsubscribe("evt", receiver.receive)
    bus.publish("evt", n=2)
    bus.subscribe("evt", receiver.receive, "demo")
    bus.unsubscribe_plugin("demo")
    bus.publish("evt", n=3)
    assert seen == [1] and not bus.subscriptions()


def test_desktop_project_selection_follows_rename_and_removal(data):
    assert state.last_project() == "默认项目" and not data.exists()
    state.remember_project("工作区")
    state.project_renamed("其他", "新名称")
    assert state.project_removed("其他", "工作区") is None
    assert state.last_project() == "工作区"
    state.project_renamed("工作区", "新名称")
    assert json.loads(data.read_bytes())["current_project"] == "新名称"
    assert state.project_removed("新名称", "新名称") == "默认项目"
    assert state.last_project() == "默认项目"


def test_project_selection_uses_existing_desktop_writer(data, monkeypatch):
    submitted = []
    monkeypatch.setattr(state, "_submit", submitted.append)
    data.write_bytes(b'{"current_project":"demo"}')
    state.project_renamed("demo", "next")
    assert submitted == [{"current_project": "next"}]
