"""依赖的每次启动、临时授权与宿主异步资源共用同一套失效边界。"""

import threading
from types import SimpleNamespace

import pytest
from PyQt5.QtCore import QObject, pyqtSignal

from drifox_zero.capabilities.pool import CapabilityDenied
from plugins.qt_frontend.capabilities import session_lifecycle
from plugins.foundation.capabilities import ui_core
from drifox_zero.capabilities.registry import CapabilityRegistry


@pytest.fixture
def reg():
    registry = CapabilityRegistry()
    yield registry
    registry.clear()


def view(reg, *ids, surface="ui"):
    return reg.build_pool(plugin="sample", surface=surface, host=None, declared=ids)


def test_optional_only_and_explicit_declaration(reg):
    pool = view(reg, "session.read")
    reg.register("session.write", lambda _: pytest.fail("未声明的可选项不能被构造"))
    hidden = []
    stop_hidden = pool.inject([], hidden.append, optional="session.write")
    assert hidden == [{}]
    stop_hidden()
    with pytest.raises(ValueError):
        pool.inject([], lambda _: None)
    ready = []
    stop = pool.inject([], ready.append, optional="session.read")
    reg.register("session.read", lambda _: 4)
    reg.unregister("session.read")
    stop()
    assert ready == [{}, {"session.read": 4}, {}]
    with pytest.raises(RuntimeError):
        ready[0].on_dispose(lambda: None)
    assert not reg._effects


def test_reentrant_setup_retires_old_resources_before_next_start(reg):
    reg.register("session.read", lambda _: 1)
    pool = view(reg, "session.read")
    events = []

    def start(ready):
        n = ready["session.read"]
        events.append(n)
        ready.on_dispose(lambda: events.append(-n))
        if n == 1:
            reg.register("session.read", lambda _: 2)
        else:
            reg.release_plugin("sample")

    pool.inject("session.read", start)
    assert events == [1, -1, 2, -2] and not reg._effects


class Backend(QObject):
    session_event = pyqtSignal(str, str, dict)


@pytest.mark.parametrize("reason", ["revoke", "replace", "unload"])
def test_session_bridge_and_retained_api_retire_together(reg, qapp, monkeypatch, reason):
    cid = "session.lifecycle"
    backend = Backend()
    monkeypatch.setattr(session_lifecycle, "registered_windows", lambda: {"w": SimpleNamespace(backend=backend)})
    reg.register(cid, session_lifecycle.session_lifecycle)
    api = view(reg, cid)[cid]()
    seen = []
    sub = api["subscribe"](lambda *args: seen.append(args[2]))
    sub["refresh"]()
    backend.session_event.emit("s1", "done", {})
    assert seen == ["s1"]
    if reason == "replace":
        reg.register(cid, lambda _: None)
    elif reason == "revoke":
        monkeypatch.setattr(reg, "resolve_declared", lambda _: set())
        reg.invalidate_declared("sample")
    else:
        reg.release_plugin("sample")
    sub["refresh"]()
    backend.session_event.emit("s2", "done", {})
    assert seen == ["s1"] and backend.receivers(backend.session_event) == 0
    with pytest.raises(CapabilityDenied):
        api["subscribe"](lambda *_: None)
    with pytest.raises(CapabilityDenied):
        api["status"]("s2")
    sub["close"]()
    assert not reg._effects and not reg._plugin_subs


@pytest.mark.parametrize("surface", ["ui", "tool"])
@pytest.mark.parametrize("reason", ["replace", "revoke"])
def test_running_and_queued_background_tasks_lose_access(reg, monkeypatch, surface, reason):
    cid = "task.background"
    reg.register(cid, ui_core._task_background, surface=surface)
    run = view(reg, cid, surface=surface)[cid]
    posted, delivered = [], []
    monkeypatch.setattr(ui_core, "post_to_main", posted.append)
    started, finish = threading.Event(), threading.Event()

    def work(handle):
        started.set()
        finish.wait(timeout=3)
        return "late"

    done = run(lambda _: "early", on_done=delivered.append)
    done._future.result(timeout=3)
    assert len(posted) == 1
    task = run(work, on_done=delivered.append)
    try:
        assert started.wait(timeout=3)
        if reason == "replace":
            reg.register(cid, lambda _: None, surface=surface)
        else:
            monkeypatch.setattr(reg, "resolve_declared", lambda _: set())
            reg.invalidate_declared("sample")
        assert task.cancelled()
    finally:
        finish.set()
        task._future.result(timeout=3)
    for callback in posted:
        callback()
    assert not delivered and not reg._effects
    with pytest.raises(CapabilityDenied):
        run(lambda _: "stale")


def test_background_revocation_detaches_bridges_on_main_thread(reg, qtbot, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    cid = "session.lifecycle"
    backend = Backend()
    widget = SimpleNamespace(backend=backend)
    monkeypatch.setattr(session_lifecycle, "registered_windows", lambda: {"w": widget})
    reg.register(cid, session_lifecycle.session_lifecycle)
    seen, threads = [], []
    detach = session_lifecycle._Subscription.detach

    def track(self, wid):
        threads.append(threading.current_thread())
        detach(self, wid)

    monkeypatch.setattr(session_lifecycle._Subscription, "detach", track)
    handle = view(reg, cid)[cid]()["subscribe"](lambda *args: seen.append(args))
    handle["refresh"]()
    with ThreadPoolExecutor(1) as worker:
        worker.submit(reg.unregister, cid).result(timeout=2)
    backend.session_event.emit("s", "late", {})
    assert not seen
    qtbot.waitUntil(lambda: backend.receivers(backend.session_event) == 0, timeout=2000)
    assert threads == [threading.main_thread()]
    handle["close"]()


@pytest.mark.parametrize("reason", ["replace", "unregister", "revoke", "batch"])
def test_failed_cleanup_cannot_interrupt_other_retirements(reg, monkeypatch, reason):
    from drifox_zero.capabilities.injection import BoundResource

    cid = "process.start"
    calls = []

    def fail():
        calls.append("bad")
        raise ValueError("broken cleanup")

    def provide(host, ctx):
        return lambda close: BoundResource(ctx, cid, close).close

    reg.register(cid, provide)
    pool = view(reg, cid)
    acquire = pool[cid]
    first = acquire(fail)
    second = acquire(lambda: calls.append("good"))
    if reason == "replace":
        reg.register(cid, lambda _: 2)
    elif reason == "batch":
        with reg.registration_batch() as batch:
            batch.register(cid, lambda _: 3)
    elif reason == "unregister":
        reg.unregister(cid)
    else:
        monkeypatch.setattr(reg, "resolve_declared", lambda _: set())
        reg.invalidate_declared("sample")
    first()
    second()
    assert calls == ["bad", "good"] and not reg._effects and not pool._scope.effects


def test_reassigning_a_legacy_service_retires_only_old_alias_resources(reg):
    from drifox_zero.capabilities.injection import BoundResource

    cid = "process.start"
    calls = []

    def provide(host, ctx):
        return lambda name: BoundResource(ctx, cid, lambda: calls.append(name)).close

    reg.register(cid, provide)
    reg.register(cid, provide, legacy_key="launch")
    pool = view(reg, cid)
    primary = pool[cid]("main")
    close = pool.legacy("launch", cid)("alias")
    reg.register("session.read", lambda _: None, legacy_key="launch")
    assert calls == ["alias"]
    close()
    primary()
    assert calls == ["alias", "main"]
    assert not reg._effects and not pool._scope.effects
