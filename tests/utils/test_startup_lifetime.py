"""慢启动、重试、关窗不滞留回调，加载仍然只在 GUI 线程继续。"""

import gc
import subprocess
import sys
import threading
import weakref
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt5 import sip
from PyQt5.QtCore import QCoreApplication, QEvent, QObject, QProcess, Qt, QTimer

from plugins.qt_frontend.utils import preheat


class _Shell(QObject):
    _opening_database = True

    def get_current_window(self):
        return self


@pytest.mark.parametrize("order", ["modules_first", "services_first", "close", "destroy"])
def test_window_imports_observe_both_startup_gates(qapp, qtbot, monkeypatch, order):
    parent = _Shell()
    callbacks = []
    calls = []

    def queue_io(owner, work, done, failed, **kwargs):
        assert owner is parent and work is preheat.warm_render_imports
        callbacks.append(done)

    def modules():
        calls.append("import")
        yield None
        calls.append("ready")

    monkeypatch.setattr(preheat, "run_startup_io", queue_io)
    steps = preheat.prepare_window_modules(parent, modules)
    if order == "modules_first":
        callbacks.pop()()
        qtbot.waitUntil(lambda: calls == ["import", "ready"])
    preheat.run_startup_steps(parent, steps, lambda: calls.append("construct"))
    if order != "modules_first":
        gate = parent.findChild(preheat.StartupReady)
        assert gate is not None
        qtbot.waitUntil(lambda: gate.receivers(gate._released) > 0)
        assert not calls
        callbacks.pop()()
        if order in ("close", "destroy"):
            if order == "destroy":
                sip.delete(parent)
            else:
                parent._opening_database = False
            qtbot.wait(30)
            assert not calls
            return
    qtbot.waitUntil(lambda: "construct" in calls)
    assert calls == ["import", "ready", "construct"]


def test_cancelled_window_import_wait_can_be_collected_before_qt_teardown(qapp, qtbot, monkeypatch):
    # 同时存在父窗、就绪信号和挂起的生成器时，GC 可能先清掉子对象的 Python 字段。
    callbacks = []
    calls = []

    def queue_io(owner, work, done, failed, **kwargs):
        callbacks.append(done)

    def start():
        parent = _Shell()
        ref = weakref.ref(parent)
        modules = preheat.prepare_window_modules(parent, lambda: iter(()))

        def waiting():
            try:
                yield from modules
            finally:
                calls.append("closed")

        preheat.run_startup_steps(parent, waiting(), lambda: calls.append("unexpected"))
        gate = parent.findChild(preheat.StartupReady)
        qtbot.waitUntil(lambda: gate.receivers(gate._released) > 0)
        callbacks.pop()()
        parent._opening_database = False
        qtbot.wait(20)
        return ref

    monkeypatch.setattr(preheat, "run_startup_io", queue_io)
    owner = start()
    gc.collect()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert owner() is None
    assert calls == ["closed"]


def test_repeated_startup_notification_advances_waiter_once(qapp, monkeypatch):
    parent = _Shell()
    scheduled, notifications, calls = [], [], []
    monkeypatch.setattr(QTimer, "singleShot", lambda delay, fn: scheduled.append(fn))

    def work():
        yield notifications.append
        calls.append("first")
        yield notifications.append
        calls.append("second")

    preheat.run_startup_steps(parent, work(), lambda: calls.append("done"))
    scheduled.pop()()
    first = notifications[0]
    first()
    first()
    assert calls == ["first"] and not scheduled
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    first()
    notifications[1]()
    assert len(scheduled) == 1
    scheduled.pop()()
    assert calls == ["first", "second", "done"]


def test_cleanup_discards_callback_before_owner_is_destroyed(qapp):
    from plugins.qt_frontend.dispatch import _OwnerCleanup

    parent = QObject()
    calls = []
    callback = Mock(side_effect=lambda: calls.append("released"))
    captured = weakref.ref(callback)
    cleanup = _OwnerCleanup(parent, callback)
    cleanup.run()
    del callback
    sip.delete(parent)
    assert calls == ["released"]
    assert captured() is None


@pytest.mark.parametrize("second_fails", [False, True])
def test_early_import_retries_once_after_services(qapp, qtbot, monkeypatch, second_fails):
    parent = _Shell()
    attempts = []

    def modules():
        attempts.append(threading.get_ident())
        yield None
        if second_fails or len(attempts) == 1:
            raise ImportError("依赖未就绪")

    monkeypatch.setattr(preheat, "run_startup_io", lambda owner, work, done, failed, **kwargs: failed())
    steps = preheat.prepare_window_modules(parent, modules)
    gate = parent.findChild(preheat.StartupReady)
    assert gate is not None
    qtbot.waitUntil(gate)
    assert attempts == [threading.get_ident()]
    if second_fails:
        with pytest.raises(ImportError, match="依赖未就绪"):
            list(steps)
    else:
        assert list(steps) == [None]
    assert attempts == [threading.get_ident()] * 2


def test_preheat_can_retry_and_skip_already_confirmed_store(monkeypatch):
    store = Mock(side_effect=[OSError(), None])
    monkeypatch.setattr(preheat, "_preheat_session_store", store)
    monkeypatch.setattr(preheat, "_done", False)
    preheat.preheat_process_level()
    assert not preheat._done
    preheat.preheat_process_level()
    preheat.preheat_process_level()
    assert store.call_count == 2
    preheat._done = False
    preheat.preheat_process_level(store_ready=True)
    assert store.call_count == 2


def test_shutdown_inside_batch_cancels_the_remaining_fast_steps(qapp, monkeypatch):
    parent = _Shell()
    events = []
    monkeypatch.setattr(preheat, "time", SimpleNamespace(monotonic=lambda: 0))
    monkeypatch.setattr(QTimer, "singleShot", lambda delay, f: f())

    def work():
        try:
            parent._opening_database = False
            yield None
            events.append("more")
        finally:
            events.append("release")

    preheat.run_startup_steps(parent, work(), lambda: events.append("done"))
    assert events == ["release"]


@pytest.mark.parametrize("kind", ["steps", "io"])
def test_completed_work_releases_callbacks_without_full_gc(qapp, monkeypatch, kind):
    parent = _Shell()
    monkeypatch.setattr(QTimer, "singleShot", lambda delay, f: f())
    monkeypatch.setattr(threading.Thread, "start", lambda thread: thread.run())
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        calls = []

        def callback():
            calls.append("done")

        ref = weakref.ref(callback)
        if kind == "steps":
            preheat.run_startup_steps(parent, (x for x in [1, None]), callback)
        else:
            preheat.run_startup_io(parent, lambda: None, callback, callback, name="startup-probe")
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        assert calls == ["done"]
        del callback
        assert ref() is None
    finally:
        if was_enabled:
            gc.enable()


def test_io_ignores_close_before_native_destruction(qapp, monkeypatch):
    parent = _Shell()
    monkeypatch.setattr(threading.Thread, "start", lambda thread: thread.run())
    after = Mock()
    preheat.run_startup_io(parent, lambda: setattr(parent, "_opening_database", False), after, after, name="closing")
    after.assert_not_called()


@pytest.mark.parametrize("mode", ["wait", "early", "close", "destroy"])
def test_database_wait_never_polls_or_resumes_during_shutdown(qapp, monkeypatch, mode):
    parent = _Shell()
    gate = preheat.StartupReady(parent)
    actions, pending = [], []
    monkeypatch.setattr(QTimer, "singleShot", lambda delay, fn: pending.append(fn))

    def work():
        try:
            actions.append("begin")
            if not gate():
                yield gate.when_ready
            actions.append("use")
        finally:
            actions.append("release")

    preheat.run_startup_steps(parent, work(), lambda: actions.append("done"))
    if mode == "early":
        gate.set()
    pending.pop()()
    if mode != "early":
        assert actions == ["begin"] and not pending
    if mode == "destroy":
        sip.delete(parent)
    else:
        if mode == "close":
            parent._opening_database = False
        gate.set()
        gate.set()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.MetaCall)
    if mode in {"wait", "early"}:
        assert len(pending) == 1
        pending.pop()()
        assert actions == ["begin", "use", "release", "done"]
    else:
        assert actions == ["begin", "release"]
    assert not pending


@pytest.mark.parametrize("legacy", [True, False])
def test_service_startup_waits_for_storage_before_publishing(qapp, monkeypatch, tmp_path, legacy):
    from drifox_zero.loaders import service_loader
    from plugins.extension_host import dependencies, host
    from plugins.extension_host.managers.plugin_manager import PluginManager

    parent = _Shell()
    gate = preheat.StartupReady(parent)
    pm = SimpleNamespace(is_initialized=lambda: True)
    providers = SimpleNamespace(get_instance=lambda: SimpleNamespace(is_ready=lambda: True))
    monkeypatch.setattr(PluginManager, "get_instance", lambda: pm)
    monkeypatch.setattr(dependencies, "base_paths", SimpleNamespace(get_app_data_dir=lambda: tmp_path))
    monkeypatch.setattr(dependencies, "provider_registry", SimpleNamespace(ProviderRegistry=providers))
    monkeypatch.setattr(host, "_discover_with_tool_preparation", lambda *args: iter_discovery())
    monkeypatch.setattr(service_loader, "service_startup_steps", lambda manager: iter(["publish"]))

    def iter_discovery():
        yield None
        return object()

    svc = object.__new__(host.PluginHostService)
    steps = svc.desktop_steps((lambda: gate()) if legacy else gate)
    assert next(steps) is None
    assert next(steps) is None
    assert next(steps) == (8 if legacy else gate.when_ready)
    gate.set()
    assert next(steps) == "publish"
    steps.close()


def test_failed_catalog_publication_falls_back_to_startup(qapp, monkeypatch):
    from plugins.qt_frontend.utils import theme_manager

    manager = SimpleNamespace(
        _themes_loaded=False,
        _theme_source_dirs=lambda: [],
        _read_catalog=lambda roots, **kwargs: {},
        _apply_catalog=Mock(side_effect=RuntimeError()),
    )
    monkeypatch.setattr(theme_manager, "theme_manager", manager)
    monkeypatch.setattr(threading.Thread, "start", lambda thread: thread.run())
    ready = Mock()
    shell = _Shell()
    preheat.prepare_appearance_async(shell, ready)
    ready.assert_called_once_with()


def test_intro_output_is_not_buffered_for_lifetime_of_app(qapp, qtbot, monkeypatch, tmp_path):
    from plugins.qt_frontend.startup_animation import StartupAnimation

    launch = QProcess.start
    output = "import sys; sys.stdout.write('x' * 65536); sys.stderr.write('y' * 65536)"

    def start(process, *_):
        launch(process, sys.executable, ["-c", output])

    monkeypatch.setattr(QProcess, "start", start)
    intro = StartupAnimation(qapp, tmp_path / "intro.py")
    shown = Mock()
    intro.show_after_playback(shown)
    qtbot.waitUntil(lambda: intro._process.state() == QProcess.ProcessState.NotRunning, timeout=5000)
    shown.assert_called_once_with()
    assert intro._process.exitCode() == 0
    assert not intro._process.readAllStandardOutput()
    assert not intro._process.readAllStandardError()


def test_blocked_worker_does_not_hold_closed_shell_callbacks(qapp, monkeypatch):
    parent = _Shell()
    workers = []
    calls = []

    def callback():
        calls.append("stale")

    monkeypatch.setattr(threading.Thread, "start", lambda thread: workers.append(thread))
    preheat.run_startup_io(parent, lambda: None, callback, callback, name="late")
    released = weakref.ref(callback)
    del callback
    assert released() is not None
    sip.delete(parent)
    assert released() is None
    workers.pop().run()
    assert not calls


def test_reload_unavailable_cleans_up_idle_guard(qapp, monkeypatch):
    from plugins.qt_frontend.utils import startup_idle

    window = _Shell()
    callback = Mock()
    state = [(2000, 10, 10)]
    collector = SimpleNamespace(get_threshold=lambda: state[-1], set_threshold=lambda *args: state.append(args))
    monkeypatch.setattr(startup_idle, "gc", collector)
    check = Mock(side_effect=RuntimeError("已卸载"))
    timer = startup_idle.StartupFreezeTimer(window, callback, reload_idle_ms=check)
    timer.stop()
    timer._check()
    timer.stop()
    monkeypatch.setattr(timer, "_elapsed", SimpleNamespace(isValid=lambda: True, elapsed=lambda: 401))
    timer._check()
    assert state[-1] == (2000, 10, 10)
    callback.assert_not_called()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert sip.isdeleted(timer)


def test_closed_stderr_and_missing_optional_probe_do_not_abort_startup():
    # 入口安装全局钩子并创建自己的 QApplication，使用独立离屏进程检查，启动后端前退出。
    code = """
import os
from pathlib import Path
from tests._desktop_isolation import isolate_desktop
isolate_desktop()
from drifox_zero import configure
configure(Path.cwd())
os.environ["DRIFOX_STARTUP_PROBE"] = "1"
os.environ["DRIFOX_WATCHDOG"] = "1"
# The optional diagnostics probe now belongs to the foundation desktop lifecycle.
# Simulate an unavailable optional implementation at the new owner, rather than
# deleting a Qt link which no longer exists.
from plugins.foundation.infra.telemetry import perf_probe
def missing_probe(*args, **kwargs):
    raise ImportError("optional performance probe unavailable")
perf_probe.start_mem_sampler = missing_probe
perf_probe.record_span = missing_probe
from plugins.qt_frontend.utils import main_thread_watchdog
write = os.write
def closed(fd, data):
    if fd == 2 and data.startswith(b"[StartupMark]"):
        raise BrokenPipeError()
    return write(fd, data)
os.write = closed
from plugins.qt_frontend import desktop
class Reached(Exception):
    pass
def stop(*args):
    raise Reached()
main_thread_watchdog.install_watchdog = stop
try:
    desktop.main(runtime=None)
except Reached:
    print("ok")
"""
    run = subprocess.run([sys.executable, "-c", code], check=True, text=True, capture_output=True, timeout=30)
    assert run.stdout.strip().endswith("ok")


@pytest.mark.parametrize("expire", [False, True])
def test_bytecode_compile_notifies_once_after_worker_or_timeout(qapp, qtbot, monkeypatch, expire):
    shell = _Shell()
    gate = preheat.StartupReady(shell)
    callbacks = []
    waiting, release = threading.Event(), threading.Event()

    def compile_sources(*sources):
        waiting.set()
        release.wait(5)

    monkeypatch.setattr(preheat, "_compile_chat_source", compile_sources)
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    monkeypatch.setattr(sys, "dont_write_bytecode", False)
    monkeypatch.setattr(sys, "pycache_prefix", None)
    monkeypatch.delitem(sys.modules, "plugins.qt_frontend.main_widget", raising=False)
    gate.when_ready(lambda: callbacks.append(threading.current_thread()))
    thread = preheat.warm_chat_bytecode(ready=gate)
    assert thread is not None
    try:
        assert waiting.wait(2)
        assert not gate()
        if expire:
            QTimer.singleShot(10, Qt.TimerType.PreciseTimer, gate.set)
            qtbot.waitUntil(lambda: sip.isdeleted(gate), timeout=2000)
    finally:
        release.set()
        thread.join(2)
    assert not thread.is_alive()
    qtbot.waitUntil(lambda: bool(callbacks), timeout=2000)
    assert callbacks == [threading.main_thread()] and gate()


@pytest.mark.parametrize("explicit", [False, True])
def test_observer_shutdown_after_partial_route_cleanup(qapp, explicit):
    from plugins.qt_frontend.utils.ui_event_guard import observe_events

    target, timer, other = QObject(), QObject(), QObject()
    kinds = (QEvent.Type.MouseButtonPress, QEvent.Type.Resize)
    stop = observe_events(target, kinds, timer)
    keep = observe_events(target, (kinds[1],), other)
    routes = target.__dict__["_drifox_event_guards"].observers
    routes.pop(kinds[0])
    if explicit:
        stop()
    sip.delete(timer)
    stop()
    assert len(routes[kinds[1]]) == 1
    routes.clear()
    sip.delete(other)
    keep()
    assert not routes


def test_delayed_widget_teardown_releases_observers_through_qt_slots(qapp):
    from PyQt5.QtWidgets import QWidget

    from plugins.qt_frontend.dispatch import _OwnerCleanup
    from plugins.qt_frontend.utils.ui_event_guard import observe_events

    target = QObject()
    owner = QWidget()
    for _ in range(14):
        observer = QObject(owner)
        observe_events(target, (QEvent.Type.Paint, QEvent.Type.Resize), observer)
        assert observer.findChild(_OwnerCleanup) is not None
    routes = target.__dict__["_drifox_event_guards"].observers
    assert len(routes[QEvent.Type.Resize]) == 14
    owner.deleteLater()
    QCoreApplication.sendPostedEvents(owner, QEvent.Type.DeferredDelete)
    assert sip.isdeleted(owner) and not routes


def test_unreferenced_freeze_timer_restores_gc_on_parent_teardown(qapp, monkeypatch):
    from PyQt5.QtWidgets import QWidget

    from plugins.qt_frontend.utils import startup_idle

    state = [(2000, 10, 10)]
    collector = SimpleNamespace(get_threshold=lambda: state[-1], set_threshold=lambda *args: state.append(args))
    monkeypatch.setattr(startup_idle, "gc", collector)
    window = QWidget()
    monkeypatch.setattr(window, "get_current_window", lambda: None, raising=False)
    startup_idle.StartupFreezeTimer(window, lambda: None)
    window.deleteLater()
    QCoreApplication.sendPostedEvents(window, QEvent.Type.DeferredDelete)
    assert state == [(2000, 10, 10), (2000, 10, 20), (2000, 10, 10)]


@pytest.mark.parametrize("requests", ["none", "expired", "repeated"])
def test_secondary_launch_waits_for_window_from_latest_request(qapp, qtbot, requests):
    activation = preheat.StartupActivation()
    window = Mock()
    window.isMinimized.return_value = True
    animation = Mock()
    if requests != "none":
        activation.request()
        timer = activation._pending
        assert timer is not None and timer.interval() == 30000 and timer.isSingleShot()
        timer.start(0)
        if requests == "expired":
            qtbot.waitUntil(lambda: not timer.isActive(), timeout=1000)
        else:
            activation.request()
            qapp.processEvents()
            assert activation._pending is timer and timer.interval() == 30000 and timer.isActive()

    activation.attach(window, animation)
    assert activation._pending is None
    if requests != "repeated":
        window.show.assert_not_called()
        animation.reveal.assert_not_called()
        activation.request()
    animation.reveal.assert_called_once_with()
    for method in (window.show, window.raise_, window.activateWindow, window.showNormal):
        method.assert_called_once_with()
