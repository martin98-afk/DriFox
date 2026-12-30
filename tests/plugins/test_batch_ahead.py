"""两份大入口可并行准备，发布次序、版本和目录仍由主线程决定。"""

import json
import threading
from queue import Queue
from types import SimpleNamespace

import pytest
from PyQt5.QtCore import QTimer

from drifox_zero.kernel import get_reloader_registry
from plugins.extension_host.loaders import batch_preflight, tool_preflight
from tools.eol_guard import write_text_keep_eol as write

FIRST, NEXT = "z-provider", "a-client"


@pytest.fixture
def pair(plugin_reload_host, monkeypatch):
    pm, host = plugin_reload_host
    entries, pending = {}, {}
    for name in (FIRST, NEXT):
        root = pm._SYSTEM_PLUGIN_DIR / name
        manifest = root / ".drifox-plugin/plugin.json"
        manifest.parent.mkdir(parents=True)
        data = {"name": name, "version": "1.0.0", "capabilities": []}
        if name == NEXT:
            data["dependencies"] = {"plugins": {FIRST: "*"}}
        write(manifest, json.dumps(data))
        entry = entries[name] = root / "ui/__init__.py"
        entry.parent.mkdir()
        write(entry, "def register_ui(reg): return 1\n" + "# padding\n" * 1800)
        assert pm.rescan_plugin(name)
        pending[name] = Queue()

    host._plugin_watcher_started = True
    host._plugin_watcher_stop = threading.Event()
    host._hot_reload_requested.connect(host._on_hot_reload_requested)
    loaded, emitted = [], []
    monkeypatch.setattr(host, "emit_plugin_changed", lambda result, name: emitted.append(name))
    monkeypatch.setattr(tool_preflight, "_pending", {})
    original = batch_preflight.BatchCompiler.submit
    workers = set()

    def submit(self, name, root, files, done):
        # 编译和缓存仍走真实后台队列。测试只控制已完成通知的先后次序。
        def hold():
            workers.add(threading.current_thread())
            pending[name].put(done)

        original(self, name, root, files, hold)

    def commit(ctx):
        entry = ctx.plugin.path / "ui/__init__.py"
        source = entry.read_text()
        code = tool_preflight.take_code(entry, source)
        namespace = {}
        exec(code or compile(source, str(entry), "exec"), namespace)
        loaded.append((ctx.plugin_name, namespace["register_ui"](None), code is not None, threading.current_thread()))
        return True

    def send(*names):
        roots, jobs = {}, {}
        for name in names:
            entry = entries[name]
            root = roots[name, "ui"] = entry.parents[1]
            jobs[name] = root, batch_preflight.collect(root, {"ui": [(2, str(entry))]}, {"ui"})
        host._deliver_watcher_batch(host._plugin_watcher_stop, tuple(roots), False, roots=roots, preflight=jobs)

    monkeypatch.setattr(batch_preflight.BatchCompiler, "submit", submit)
    get_reloader_registry().register("ui", commit)
    try:
        send(NEXT, FIRST)
        host._do_debounced_reload()
        first, ahead = (pending[name].get(timeout=5) for name in (FIRST, NEXT))
        assert not loaded and len(workers) == 2 and threading.main_thread() not in workers
        yield SimpleNamespace(
            pm=pm,
            host=host,
            first=first,
            ahead=ahead,
            loaded=loaded,
            emitted=emitted,
            entry=entries[NEXT],
            send=send,
            next_job=pending[NEXT],
        )
    finally:
        host._stop_plugin_watcher(wait=False)
        for worker in workers:
            worker.join(timeout=3)
            assert not worker.is_alive()


def _wait_for_second(pair, qtbot):
    pair.first()
    qtbot.waitUntil(lambda: pair.emitted == [FIRST] and pair.host._reload_batch.preparing)
    pulse = threading.Event()
    QTimer.singleShot(0, pulse.set)
    qtbot.waitUntil(pulse.is_set)
    assert pair.emitted == [FIRST]


@pytest.mark.parametrize("ahead_first", [False, True])
def test_preparation_order_does_not_change_dependency_order(pair, qtbot, ahead_first):
    if ahead_first:
        pair.ahead()
        assert not pair.loaded
        pair.first()
    else:
        _wait_for_second(pair, qtbot)
        pair.ahead()
    qtbot.waitUntil(lambda: not pair.host._reload_pending)
    assert pair.emitted == [FIRST, NEXT]
    assert pair.loaded == [(name, 1, True, threading.main_thread()) for name in (FIRST, NEXT)]
    assert pair.next_job.empty()


@pytest.mark.parametrize("already_waiting", [False, True])
def test_resave_does_not_publish_prepared_old_bytes(pair, qtbot, already_waiting):
    if already_waiting:
        _wait_for_second(pair, qtbot)
    write(pair.entry, pair.entry.read_text().replace("return 1", "return 2"))
    pair.send(NEXT)
    if already_waiting:
        pair.ahead()
    else:
        pair.first()
    qtbot.waitUntil(lambda: not pair.next_job.empty())
    pair.next_job.get_nowait()()
    if not already_waiting:
        pair.ahead()
    qtbot.waitUntil(lambda: not pair.host._reload_pending)
    assert pair.emitted == [FIRST, NEXT]
    assert pair.loaded[-1] == (NEXT, 2, True, threading.main_thread())
    assert not pair.host._pending_preflight


@pytest.mark.parametrize("stop", [False, True])
def test_late_notification_after_source_switch_or_restart(pair, monkeypatch, qtbot, stop):
    _wait_for_second(pair, qtbot)
    if stop:
        pair.host._stop_plugin_watcher(wait=False)
        pair.host._plugin_watcher_stop = threading.Event()
        pair.host._reload_stopped = False
        pair.host._plugin_watcher_started = True
    else:
        pm = pair.pm
        user = pm._app_data_dir / pm._USER_PLUGIN_DIR_NAME / NEXT
        (user / ".drifox-plugin").mkdir(parents=True)
        write(user / ".drifox-plugin/plugin.json", json.dumps({"name": NEXT, "capabilities": []}))
        (user / "ui").mkdir()
        write(user / "ui/__init__.py", "def register_ui(reg): return 3")
        monkeypatch.setattr(pm, "_allow_user_override", lambda: True)
        assert pm.rescan_plugin(NEXT) and pm.get_plugin(NEXT).path == user
    pair.ahead()
    # 即使停止已同步清空 pending，也须等已排队的回调走完。
    delivered = threading.Event()
    QTimer.singleShot(0, delivered.set)
    qtbot.waitUntil(lambda: delivered.is_set() and not pair.host._reload_pending)
    assert pair.emitted == [FIRST]
    assert len(pair.loaded) == 1
    assert not pair.host._pending_preflight and not pair.host._pending_watch_roots
