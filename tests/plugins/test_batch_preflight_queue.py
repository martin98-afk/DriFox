"""超出监听预编译限额后的调度、授权和文件事件回归。"""

import os
import threading
from types import SimpleNamespace

import pytest

from drifox_zero.kernel import get_reloader_registry
from plugins.extension_host import reload_events
from plugins.extension_host.loaders import batch_preflight, tool_preflight
from tools.eol_guard import write_text_keep_eol as write


@pytest.fixture
def queued(plugin_reload_host, monkeypatch):
    pm, host = plugin_reload_host
    root = pm._SYSTEM_PLUGIN_DIR / "queued"
    manifest = root / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    write(manifest, '{"name":"queued","api_version":2,"capabilities":["session.read"]}')
    entry = root / "ui/__init__.py"
    entry.parent.mkdir()
    write(entry, "def register_ui(reg): pass\n" + "# padding\n" * 800)
    assert pm.rescan_plugin(root.name)
    host._plugin_watcher_started = True
    host._plugin_watcher_stop = threading.Event()
    host._hot_reload_requested.connect(host._on_hot_reload_requested)
    calls, events = [], []
    monkeypatch.setattr(host, "emit_plugin_changed", lambda result, name: events.append(name))
    monkeypatch.setattr(tool_preflight, "_pending", {})
    get_reloader_registry().register("ui", lambda ctx: calls.append(ctx.plugin) or True)
    ready, release = threading.Event(), threading.Event()
    original = batch_preflight.prepare
    workers = []

    def hold(*args):
        workers.append(threading.current_thread())
        original(*args)
        ready.set()
        release.wait(5)

    monkeypatch.setattr(batch_preflight, "prepare", hold)

    def send():
        key = root.name, "ui"
        host._deliver_watcher_batch(
            host._plugin_watcher_stop,
            (key,),
            False,
            roots={key: root},
            preflight={root.name: (root, {"ui": {str(entry)}})},
        )

    try:
        send()
        host._do_debounced_reload()
        assert ready.wait(2)
        assert not calls and not events and threading.current_thread() not in workers
        yield pm, host, entry, send, calls, events, release, workers
    finally:
        release.set()
        host._stop_plugin_watcher(wait=False)
        for worker in workers:
            worker.join(timeout=3)
            assert not worker.is_alive()


def test_resave_and_revocation_while_compiling(queued, qtbot):
    pm, host, entry, send, calls, events, release, workers = queued
    stamp = entry.stat()
    write(entry, entry.read_text().replace("reg", "Reg"))
    os.utime(entry, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert stamp.st_size == entry.stat().st_size
    manifest = entry.parents[1] / ".drifox-plugin/plugin.json"
    write(manifest, '{"name":"queued","api_version":2,"capabilities":[]}')
    for _ in range(10):
        send()
    release.set()
    qtbot.waitUntil(lambda: not host._reload_pending)
    assert calls == [pm.get_plugin("queued")] and calls[0].manifest["capabilities"] == []
    assert events == ["queued"] and len(workers) == 1
    assert not host._pending_preflight and not host._pending_watch_roots
    assert tool_preflight.take_code(entry, entry.read_text()) is None


@pytest.mark.parametrize("operation", ["stop", "switch", "disable"])
def test_cannot_deliver_retired_job(queued, operation, monkeypatch, qtbot):
    pm, host, entry, send, calls, events, release, workers = queued
    if operation == "stop":
        host._stop_plugin_watcher(wait=False)
        host._plugin_watcher_stop = threading.Event()
        host._reload_stopped = False
        host._plugin_watcher_started = True
    elif operation == "switch":
        user = pm._app_data_dir / pm._USER_PLUGIN_DIR_NAME / "queued/.drifox-plugin/plugin.json"
        user.parent.mkdir(parents=True)
        write(user, '{"name":"queued","capabilities":[]}')
        monkeypatch.setattr(pm, "_allow_user_override", lambda: True)
        assert pm.rescan_plugin("queued") and pm.get_plugin("queued").path == user.parents[1]
    else:
        monkeypatch.setattr(pm, "_get_disabled_set", lambda: {"queued"})
    release.set()
    if operation == "stop":
        qtbot.waitUntil(lambda: not workers[0].is_alive())
    qtbot.waitUntil(lambda: not host._reload_pending)
    assert not any(calls)
    if operation != "disable":
        assert not events
    else:
        assert pm.get_plugin("queued").disabled_by_user
    assert not host._pending_preflight and not host._pending_watch_roots


def test_compiler_failure_still_dispatches_in_order(plugin_reload_host, monkeypatch, qtbot):
    pm, host = plugin_reload_host
    calls = []
    host._pending_preflight = {}
    monkeypatch.setattr(host, "emit_plugin_changed", lambda result, name: calls.append(name))

    def unavailable(*args):
        raise ValueError("编译器不可用")

    monkeypatch.setattr(batch_preflight, "prepare", unavailable)
    for name in ("b", "a"):
        root = pm._SYSTEM_PLUGIN_DIR / name
        manifest = root / ".drifox-plugin/plugin.json"
        manifest.parent.mkdir(parents=True)
        write(manifest, '{"name":"' + name + '"}')
        assert pm.rescan_plugin(name)
        host._pending_preflight[name] = (root, {"ui": {str(root / "ui/__init__.py")}})
        host._schedule_debounced_reload(name, "ui", delay=1)
    try:
        qtbot.waitUntil(lambda: not host._reload_pending)
        assert calls == ["a", "b"]
    finally:
        host._stop_plugin_watcher(wait=False)


def test_partial_notifications_do_not_extend_window_or_hide_deletes(tmp_path, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(reload_events, "time", SimpleNamespace(time=lambda: now[0]))
    recent = reload_events.RecentChanges()
    key = "demo", "ui"
    a, b = tmp_path / "a.py", tmp_path / "b.py"
    write(a, "v = 1")
    write(b, "v = 2")

    def duplicate(*paths, kind=2):
        return recent.duplicate(key, reload_events.file_revision([(kind, path) for path in paths]), None)

    assert not duplicate(a, b)
    now[0] += 9
    assert duplicate(a) and duplicate(b) and duplicate(a, b)
    now[0] += 2
    assert not duplicate(b)
    write(b, "v = 3")
    assert not duplicate(b)
    assert not duplicate(b, kind=3)
    assert not duplicate(b)


def test_native_burst_prepares_in_dependency_order(plugin_reload_host, monkeypatch, qtbot):
    """原生通知进入抑制窗口，放行后不需要再保存一次。字典序最后的提供者必须先执行。"""
    import json
    import pathlib
    import time

    import watchfiles

    pm, host = plugin_reload_host
    names = ["z-provider", *(f"client-{i}" for i in range(8))]
    paths = {}
    for name in names:
        root = pm._SYSTEM_PLUGIN_DIR / name
        manifest = root / ".drifox-plugin/plugin.json"
        manifest.parent.mkdir(parents=True)
        data = {"name": name, "version": "1.0.0", "capabilities": []}
        if name != names[0]:
            data["dependencies"] = {"plugins": {names[0]: "*"}}
        write(manifest, json.dumps(data))
        entry = root / "ui/__init__.py"
        entry.parent.mkdir()
        write(entry, "def register_ui(reg): pass\n")
        paths[name] = entry
        assert pm.rescan_plugin(name)
    ready = threading.Event()
    real_watch = watchfiles.watch
    loaded, emitted, prepared = [], [], []
    original = batch_preflight.prepare

    def observe(*args, **kwargs):
        for events in real_watch(*args, **kwargs):
            ready.set()
            yield events

    def prepare(name, *args):
        prepared.append(name)
        original(name, *args)

    def commit(ctx):
        path = paths[ctx.plugin_name]
        code = tool_preflight.take_code(path, path.read_text())
        loaded.append((ctx.plugin_name, code is not None, threading.current_thread()))
        return True

    def captured():
        with host._watcher_pending_lock:
            return set(paths.values()) <= {pathlib.Path(p) for _, p in host._watcher_pending_changes}

    monkeypatch.setattr(watchfiles, "watch", observe)
    monkeypatch.setattr(batch_preflight, "prepare", prepare)
    monkeypatch.setattr(host, "emit_plugin_changed", lambda result, name: emitted.append(name))
    monkeypatch.setattr(tool_preflight, "_pending", {})
    get_reloader_registry().register("ui", commit)
    host._start_plugin_watcher()
    try:
        qtbot.waitUntil(ready.is_set, timeout=5000)
        host._watcher_baseline_until = time.time() + 15
        for path in paths.values():
            write(path, "def register_ui(reg): pass\n" + "# padding\n" * 800)
        qtbot.waitUntil(captured, timeout=5000)
        assert not loaded
        host._watcher_baseline_until = host._suppress_watcher_until = 0
        qtbot.waitUntil(lambda: len(emitted) >= len(names), timeout=6000)
        assert prepared == emitted == names
        assert loaded == [(name, True, threading.main_thread()) for name in names]
    finally:
        host._stop_plugin_watcher()


def test_idle_worker_releases_its_compiler_and_accepts_next_batch(tmp_path, monkeypatch):
    prepared, closed = [], []
    finished = threading.Event()
    monkeypatch.setattr(batch_preflight, "prepare", lambda *args: prepared.append(threading.current_thread()))
    monkeypatch.setattr(tool_preflight, "close_compiler", lambda: closed.append(threading.current_thread()))
    compiler = batch_preflight.BatchCompiler()

    def submit():
        finished.clear()
        compiler.submit("sample", tmp_path, {}, finished.set)
        assert finished.wait(2)

    try:
        submit()
        submit()
        assert prepared[0] is prepared[1]
        prepared[0].join(timeout=3)
        assert closed == [prepared[0]]
        submit()
        assert prepared[-1] is not prepared[0]
    finally:
        compiler.close()
        if prepared:
            prepared[-1].join(timeout=3)
    assert closed == [prepared[0], prepared[-1]]


def test_complex_bundled_source_batch_queues_only_multiple_large_sources(tmp_path):
    small, large = tmp_path / "small.py", tmp_path / "large.py"
    small.write_bytes(b"x" * 1024)
    large.write_bytes(b"x" * (256 * 1024))
    assert not batch_preflight.needs_source_queue([(2, large)])
    assert not batch_preflight.needs_source_queue([(2, small), (3, large)])
    assert batch_preflight.needs_source_queue([(2, small), (2, large)])


def test_bundled_source_resave_allows_only_one_more_preflight(plugin_reload_host, monkeypatch):
    from drifox_zero import distribution
    from plugins.extension_host.host import _ReloadBatch

    pm, host = plugin_reload_host
    name = "queued-source"
    root = pm._SYSTEM_PLUGIN_DIR / name
    manifest = root / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    write(manifest, '{"name":"queued-source"}')
    assert pm.rescan_plugin(name)
    monkeypatch.setattr(distribution, "bundled", lambda: {name: {}})
    first, second = root / "one.py", root / "two.py"
    host._pending_source_paths = {name: {first, second}}
    host._pending_preflight = {name: (root, {"services": {str(first)}})}
    calls = []

    class Compiler:
        def submit(self, name, root, files, callback):
            calls.append(files)
    host._batch_compiler = Compiler()
    batch = _ReloadBatch({name: {(name, "services")}})
    try:
        assert host._prepare_batch_target(batch, name)
        assert calls == [{"services": {str(first), str(second)}}]
        for expected in (True, False):
            batch.preparing = False
            batch.prepared = name
            host._pending_preflight[name] = (root, {"services": {str(second)}})
            assert host._prepare_batch_target(batch, name) is expected
        assert len(calls) == 2
        assert not host._pending_preflight
    finally:
        host._batch_compiler = None
