"""隔离的 watchfiles → Qt → 宿主 → 磁盘工具链，覆盖连续保存与静默恢复。"""

import threading
import time

import watchfiles

from plugins.tool_backend.loaders import plugin_tool_loader
from plugins.tool_backend.toolkit.registry import ToolRegistry
from tools.eol_guard import write_text_keep_eol


def test_watcher_import_does_not_hold_the_ui_thread(plugin_reload_host, monkeypatch):
    _, svc = plugin_reload_host
    started, release = threading.Event(), threading.Event()
    calls = []

    def delayed_backend(prefixes):
        calls.append(threading.current_thread())
        started.set()
        release.wait(2)
        raise ImportError("模拟监听库不可用")

    monkeypatch.setattr(svc, "_watch_backend", delayed_backend)
    try:
        svc._start_plugin_watcher()
        assert started.wait(2)
        assert calls == [svc._plugin_watcher_thread]
        assert calls[0].is_alive() and calls[0] is not threading.main_thread()
    finally:
        release.set()
        svc._stop_plugin_watcher()
    assert not calls[0].is_alive()


def test_native_watcher_updates_a_tool_without_an_extra_save(plugin_reload_host, monkeypatch, qtbot):
    pm, svc = plugin_reload_host
    name = "watch-live"
    root = pm._SYSTEM_PLUGIN_DIR / name
    manifest = root / ".drifox-plugin" / "plugin.json"
    tool = root / "tools" / "example.py"
    manifest.parent.mkdir(parents=True)
    tool.parent.mkdir()
    write_text_keep_eol(manifest, '{"name":"watch-live","api_version":2,"capabilities":[]}')
    source = (
        "def register(registry):\n"
        "    registry.register('live_probe', {'description': 'probe', 'parameters': "
        "{'type': 'object', 'properties': {}}}, impl=lambda: VERSION, danger='safe')\n"
    )
    write_text_keep_eol(tool, source + "VERSION = 0\n")
    registry = ToolRegistry()
    watcher = plugin_tool_loader.PluginToolWatcher(registry, roots=[pm._SYSTEM_PLUGIN_DIR])
    monkeypatch.setattr(plugin_tool_loader, "ensure_plugin_tool_watcher", lambda: watcher)
    calls = []
    ready = threading.Event()
    real_watch = watchfiles.watch

    def observe(*args, **kwargs):
        for batch in real_watch(*args, **kwargs):
            ready.set()  # 首次超时意味着原生监听已就绪
            yield batch

    monkeypatch.setattr(watchfiles, "watch", observe)
    monkeypatch.setattr(
        svc,
        "emit_plugin_changed",
        lambda result, plugin: calls.append((plugin, result["tools"], threading.current_thread())),
    )
    svc._watcher_suppress_refs = 0
    svc._suppress_watcher_until = 0.0
    try:
        assert svc._do_single_reload(name, "tools")["tools"]
        assert registry.get("live_probe").impl() == 0
        svc._start_plugin_watcher()
        qtbot.waitUntil(ready.is_set, timeout=5000)
        svc._watcher_baseline_until = time.time() + 10
        write_text_keep_eol(tool, source + "VERSION = 1\n")
        qtbot.waitUntil(lambda: svc._watcher_pending_reload, timeout=5000)
        assert not calls
        svc._watcher_baseline_until = 0
        qtbot.waitUntil(lambda: len(calls) >= 1, timeout=5000)
        assert registry.get("live_probe").impl() == 1
        write_text_keep_eol(tool, source + "VERSION = 2\n")
        qtbot.waitUntil(lambda: len(calls) >= 2, timeout=5000)
        assert registry.get("live_probe").impl() == 2
        write_text_keep_eol(tool, "def register(")
        qtbot.waitUntil(lambda: len(calls) >= 3, timeout=5000)
        assert registry.get("live_probe").impl() == 2
        write_text_keep_eol(tool, source + "VERSION = 3\n")
        qtbot.waitUntil(lambda: len(calls) >= 4, timeout=5000)
        assert registry.get("live_probe").impl() == 3
        tool.unlink()
        qtbot.waitUntil(lambda: len(calls) >= 5, timeout=5000)
        assert registry.get("live_probe") is None
        assert calls == [(name, success, threading.main_thread()) for success in (True, True, False, True, True)]
    finally:
        svc._stop_plugin_watcher()
        watcher.unload_plugin(name)


def test_slice_preserves_reentrant_requests_and_isolates_failures(plugin_reload_host, monkeypatch):
    _, svc = plugin_reload_host
    outstanding, emitted = [], []
    monkeypatch.setattr(svc, "_RELOAD_BUDGET_MS", 0)
    monkeypatch.setattr(
        "plugins.foundation.infra.dispatch.call_later", lambda delay, task: outstanding.append(task)
    )

    def reload(plugin, component):
        if plugin == "a":
            svc._schedule_debounced_reload("c", "ui")
            raise RuntimeError("bad component")
        return {component: True}

    monkeypatch.setattr(svc, "_do_single_reload", reload)
    monkeypatch.setattr(svc, "emit_plugin_changed", lambda result, name: emitted.append((name, result)))
    svc._pending_reload_targets = {("b", "commands"), ("a", "ui")}
    svc._do_debounced_reload()
    assert not emitted and len(outstanding) == 1
    outstanding.pop()()
    assert emitted == [("b", {"commands": True})] and len(outstanding) == 1
    outstanding.pop()()
    assert emitted[-1] == ("c", {"ui": True})
    assert not outstanding and not svc._reload_pending


def test_retired_timer_cannot_consume_reopened_window_batch(plugin_reload_host, monkeypatch):
    _, svc = plugin_reload_host
    timers, calls = [], []
    monkeypatch.setattr(
        "plugins.foundation.infra.dispatch.call_later", lambda delay, task: timers.append(task)
    )
    monkeypatch.setattr(svc, "_do_single_reload", lambda name, part: calls.append((name, part)) or {})
    monkeypatch.setattr(svc, "emit_plugin_changed", lambda *args: None)
    svc._schedule_debounced_reload("old", "tools")
    svc._stop_plugin_watcher()
    svc._reload_stopped = False
    svc._schedule_debounced_reload("new", "ui")
    timers[0]()
    assert calls == []
    timers[1]()
    assert calls == [("new", "ui")]


def test_root_check_uses_original_event_spelling(plugin_reload_host, monkeypatch):
    _, svc = plugin_reload_host
    path = "/Data/Test-Plugin"
    monkeypatch.setattr("os.path.isdir", lambda p: p == path)
    assert not svc._confirm_plugin_root_deleted("test", {path.lower(): "test"}, [(3, path)])


def test_large_batch_skips_revision_cache_without_losing_reload(monkeypatch):
    from plugins.extension_host import reload_events

    def unexpected(path):
        raise AssertionError(path)

    with monkeypatch.context() as patch:
        patch.setattr(reload_events.os, "stat", unexpected)
        revision = reload_events.file_revision([(2, str(i)) for i in range(5000)])
    assert revision is None
    assert not reload_events.RecentChanges().duplicate(("demo", "ui"), revision, time.time())


def test_watcher_switches_sources_only_if_override_is_allowed(plugin_reload_host, monkeypatch):
    from drifox_zero.capabilities.registry import CapabilityRegistry
    from drifox_zero.kernel import get_reloader_registry

    pm, svc = plugin_reload_host
    name = "switch-probe"
    built_in = pm._SYSTEM_PLUGIN_DIR / name
    user = pm._app_data_dir / pm._USER_PLUGIN_DIR_NAME / name
    manifest = ".drifox-plugin/plugin.json"
    for root in (built_in, user):
        (root / manifest).parent.mkdir(parents=True)
        (root / "skills").mkdir()
    monkeypatch.setattr(pm, "_allow_user_override", lambda: False)
    write_text_keep_eol(built_in / manifest, '{"name":"switch-probe"}')
    assert pm.rescan_plugin(name)
    reg = CapabilityRegistry()
    monkeypatch.setattr(CapabilityRegistry, "_instance", reg)
    old = reg.build_pool(surface="tool", host=None, plugin=name)
    retired = []
    old.on_dispose(lambda: retired.append("system"))
    emitted, loads = [], []
    svc._hot_reload_requested.connect(lambda n, c: emitted.append((n, c)))
    get_reloader_registry().register("skills", lambda ctx: loads.append(ctx.plugin and ctx.plugin.path) or True)
    write_text_keep_eol(user / manifest, '{"name":"switch-probe"}')
    new_event = [(1, str(user / manifest))]
    svc._emit_precise_known_changes(new_event, svc._build_plugin_path_index())
    assert not emitted and not retired
    monkeypatch.setattr(pm, "_allow_user_override", lambda: True)
    svc._emit_precise_known_changes(new_event, svc._build_plugin_path_index())
    assert emitted == [(name, "__manifest__")]
    assert svc._do_single_reload(*emitted.pop())["skills"]
    assert loads == [None, user] and retired == ["system"]
    assert pm.get_plugin(name).path == user
    svc._emit_precise_known_changes([(2, str(built_in / manifest))], svc._build_plugin_path_index())
    assert not emitted
    (user / manifest).unlink()
    svc._emit_precise_known_changes([(3, str(user / manifest))], svc._build_plugin_path_index())
    assert svc._do_single_reload(*emitted.pop())["skills"]
    assert loads == [None, user, None, built_in]


def test_watcher_binds_tool_and_pool_to_manifest_name(plugin_reload_host, monkeypatch):
    from drifox_zero.capabilities.registry import CapabilityRegistry

    pm, svc = plugin_reload_host
    svc._agent_manager = None
    root = pm._app_data_dir / pm._USER_PLUGIN_DIR_NAME / "folder-copy"
    manifest = root / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    (root / "tools").mkdir()
    write_text_keep_eol(manifest, '{"name":"named-plugin","api_version":2,"capabilities":["session.read"]}')
    write_text_keep_eol(
        root / "tools" / "entry.py",
        (
            "def probe():\n"
            "    from drifox_zero.sdk import caps_for\n"
            "    return caps_for('session.read')\n"
            "def register(registry):\n"
            "    registry.register('alias_probe', {'description':'probe','parameters': {'type':'object', 'properties':{}}}, "
            "impl=probe, danger='safe')\n"
        ),
    )
    caps = CapabilityRegistry()
    caps.register("session.read", lambda _: "matched", surface="tool")
    monkeypatch.setattr(CapabilityRegistry, "_instance", caps)
    monkeypatch.setattr("drifox_zero.capabilities.bootstrap.ensure_registered", lambda _: None)
    watcher = plugin_tool_loader.PluginToolWatcher(ToolRegistry(), roots=[root.parent])
    monkeypatch.setattr(plugin_tool_loader, "ensure_plugin_tool_watcher", lambda: watcher)
    seen = []
    svc._hot_reload_requested.connect(lambda n, c: seen.append((n, c)))
    svc._emit_precise_known_changes([(1, str(manifest))], {})
    assert seen == [("__NEW__", "named-plugin")]
    assert not pm.has_plugin("named-plugin")
    try:
        assert svc._do_single_reload(*seen.pop())["tools"]
        assert pm.get_plugin("named-plugin").path == root
        entry = watcher._registry.get("alias_probe")
        assert entry.source == "plugin:named-plugin"
        assert entry.impl() == "matched"
        assert watcher.reload_plugin("named-plugin")
        assert watcher._registry.get("alias_probe").impl() == "matched"
    finally:
        watcher.unload_plugin("named-plugin")


def test_required_dependency_and_disposers_follow_two_lifetimes(plugin_reload_host, monkeypatch, qtbot):
    """以 Cordis 3.18.1 的依赖移除、恢复、重复释放顺序为行为参照。"""
    from drifox_zero.capabilities.registry import CapabilityRegistry
    from drifox_zero.kernel import get_reloader_registry

    pm, svc = plugin_reload_host
    caps = CapabilityRegistry()
    monkeypatch.setattr(CapabilityRegistry, "_instance", caps)
    monkeypatch.setattr(svc, "emit_plugin_changed", lambda *args: None)
    root = pm._SYSTEM_PLUGIN_DIR
    consumer = root / "consumer" / ".drifox-plugin" / "plugin.json"
    provider = root / "provider" / ".drifox-plugin" / "plugin.json"
    consumer.parent.mkdir(parents=True)
    provider.parent.mkdir(parents=True)
    (consumer.parent.parent / "skills").mkdir()
    write_text_keep_eol(consumer, '{"name":"consumer","dependencies":{"plugins":{"provider":"*"}}}')
    events = []

    def activate(ctx):
        if ctx.plugin_name == "consumer" and ctx.plugin is not None:
            events.append("start")
            pool = caps.build_pool(surface="ui", host=None, plugin="consumer")
            release = pool.on_dispose(lambda: events.append("early"))
            pool.on_dispose(lambda: events.append("stop"))
            release()
            release()
        return True

    get_reloader_registry().register("skills", activate)
    svc._reload_single_plugin("consumer", "__manifest__")
    assert pm.get_plugin("consumer").load_blocked and not events
    for i in range(2):
        write_text_keep_eol(provider, '{"name":"provider","version":"1.0.0"}')
        svc._reload_single_plugin("provider", "__manifest__")
        qtbot.waitUntil(lambda: len(events) >= 3 * i + 2, timeout=3000)
        if i == 0:
            provider.unlink()
            svc._reload_single_plugin("provider", "__manifest__")
        else:
            consumer.unlink()
            svc._reload_single_plugin("consumer", "__manifest__")
            caps.release_plugin("consumer")
            provider.unlink()
            svc._reload_single_plugin("provider", "__manifest__")
        assert events == ["start", "early", "stop"] * (i + 1)


def test_exit_waits_for_compiler_cleanup_outside_gui_thread(plugin_reload_host):
    """隔离编译器在监听线程销毁。进程退出不能绕过 finally，Qt 线程也不能等监听超时。"""
    _, svc = plugin_reload_host
    stopped, joined, release = threading.Event(), threading.Event(), threading.Event()
    joins = []

    class Watcher:
        def is_alive(self):
            return True

        def join(self, timeout):
            joins.append((threading.current_thread(), timeout, stopped.is_set()))
            joined.set()
            release.wait(timeout=2)

    svc._plugin_watcher_stop = stopped
    svc._plugin_watcher_thread = Watcher()
    svc._plugin_watcher_refcount = 1
    try:
        svc._stop_plugin_watcher(wait=False)
        assert stopped.is_set() and joined.wait(timeout=1)
        worker, timeout, signalled = joins[0]
        assert signalled and 0 < timeout <= 5
        assert worker is not threading.current_thread() and not worker.daemon and worker.is_alive()
        assert svc._plugin_watcher_thread is None
        svc._stop_plugin_watcher(wait=False)
        assert len(joins) == 1
    finally:
        release.set()
        if joins and joins[0][0] is not threading.current_thread():
            joins[0][0].join(timeout=2)


def test_watcher_recovers_after_native_failure_and_checks_gap(plugin_reload_host, monkeypatch, qtbot):
    from drifox_zero.loaders import live_source

    pm, svc = plugin_reload_host
    root = pm._SYSTEM_PLUGIN_DIR / "events"
    root.mkdir(parents=True, exist_ok=True)
    file = root / "ui/view.py"
    previous = root / "tools/probe.py"
    started = threading.Event()
    calls, scans, deliveries = [], [], []

    def interrupted(*roots, stop_event, **kwargs):
        calls.append(roots)
        assert started.wait(3)
        if len(calls) == 1:
            yield {(2, str(previous))}
            raise OSError("模拟原生监听句柄失效")
        yield set()
        yield {(2, str(previous))}
        stop_event.wait(5)

    def changes():
        scans.append(1)
        return set() if len(scans) == 1 else {file}

    monkeypatch.setattr(watchfiles, "watch", interrupted)
    monkeypatch.setattr(live_source, "track_sources", lambda: None)
    monkeypatch.setattr(live_source, "missed_changes", changes)
    monkeypatch.setattr(svc, "_dispatch_watcher_changes", lambda events, _: deliveries.append(set(events)))
    svc._start_plugin_watcher()
    try:
        svc._watcher_baseline_until = 0
        started.set()
        qtbot.waitUntil(lambda: len(deliveries) == 3, timeout=5000)
        assert deliveries == [{(2, str(path))} for path in (previous, file, previous)]
        assert len(scans) == len(calls) == 2 and calls[0] == calls[1]
    finally:
        svc._stop_plugin_watcher()


def test_watcher_replays_community_tool_saved_while_disconnected(plugin_reload_host, monkeypatch, qtbot):
    from drifox_zero.loaders import live_source

    pm, svc = plugin_reload_host
    name = "gap-tool"
    root = pm._SYSTEM_PLUGIN_DIR / name
    manifest = root / ".drifox-plugin/plugin.json"
    tool = root / "tools/probe.py"
    ignored = root / "deps/vendor.py"
    manifest.parent.mkdir(parents=True)
    tool.parent.mkdir()
    ignored.parent.mkdir()
    write_text_keep_eol(manifest, '{"name":"gap-tool","api_version":2,"capabilities":[]}')
    source = (
        "def register(registry):\n"
        "    registry.register('gap_probe', {'description': 'probe', 'parameters': "
        "{'type': 'object', 'properties': {}}}, impl=lambda: VERSION, danger='safe')\n"
    )
    write_text_keep_eol(tool, source + "VERSION = 1\n")
    registry = ToolRegistry()
    watcher = plugin_tool_loader.PluginToolWatcher(registry, roots=[pm._SYSTEM_PLUGIN_DIR])
    monkeypatch.setattr(plugin_tool_loader, "ensure_plugin_tool_watcher", lambda: watcher)
    monkeypatch.setattr(live_source, "missed_changes", set)
    active = threading.Event()
    calls, batches = [], []
    dispatch = svc._dispatch_watcher_changes

    def observe(events, index):
        batches.append(set(events))
        dispatch(events, index)

    def interrupted(*roots, stop_event, **kwargs):
        calls.append(roots)
        assert active.wait(3)
        if len(calls) == 1:
            yield set()
            raise OSError("模拟社区插件保存前中断")
        write_text_keep_eol(tool, source + "VERSION = 2\n")
        write_text_keep_eol(ignored, "VERSION = 3\n")
        yield set()
        stop_event.wait(6)

    monkeypatch.setattr(svc, "_dispatch_watcher_changes", observe)
    monkeypatch.setattr(watchfiles, "watch", interrupted)
    svc._watcher_suppress_refs = 0
    svc._suppress_watcher_until = 0.0
    try:
        assert svc._do_single_reload(name, "tools")["tools"]
        assert registry.get("gap_probe").impl() == 1
        svc._start_plugin_watcher()
        svc._watcher_baseline_until = 0
        active.set()
        qtbot.waitUntil(lambda: registry.get("gap_probe").impl() == 2, timeout=5000)
        assert batches == [{(2, str(tool))}]
    finally:
        svc._stop_plugin_watcher()
        watcher.unload_plugin(name)


def test_watcher_repeated_open_failure_backs_off_until_cancelled():
    from plugins.extension_host.host import _watch_batches

    delays = []

    class Stop:
        def is_set(self):
            return False

        def wait(self, delay):
            delays.append(delay)
            return len(delays) == 8

    def broken(*args, **kwargs):
        raise OSError("暂时无法访问目录")

    assert list(_watch_batches(broken, (), None, Stop())) == []
    assert delays == [0.1, 0.2, 0.4, 0.8, 1.6, 3.2, 5.0, 5.0]


def test_pyqt5_layout_watcher_switches_and_recovers(plugin_reload_host, monkeypatch, qtbot):
    import json
    import shutil
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    pm, svc = plugin_reload_host
    name = "watch-pyqt5-layout"
    root = pm._SYSTEM_PLUGIN_DIR / name
    manifest = root / ".drifox-plugin/plugin.json"
    legacy = root / "ui/__init__.py"
    primary = root / "ui/pyqt5/__init__.py"
    manifest.parent.mkdir(parents=True)
    legacy.parent.mkdir()
    write_text_keep_eol(manifest, json.dumps({"name": name, "api_version": 2,
        "components": {"ui": True}, "frontends": ["pyqt5"], "capabilities": ["ui.slots"]}))
    def source(title):
        return ("from PyQt5.QtWidgets import QWidget\n"
                "def register_ui(registry):\n"
                "    registry['ui.slots']('register', slot='card:floating', "
                "entry_id='watch-pyqt5-probe', widget_class=QWidget, "
                f"container='right', title={title!r})\n")
    write_text_keep_eol(legacy, source("legacy"))
    registry = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "_instance", registry)
    def title():
        row = registry.get_floating_cards().get("watch-pyqt5-probe")
        return row.title if row else None
    ready = threading.Event()
    real_watch = watchfiles.watch
    def observe(*args, **kwargs):
        for batch in real_watch(*args, **kwargs):
            ready.set()
            yield batch
    monkeypatch.setattr(watchfiles, "watch", observe)
    calls = []
    monkeypatch.setattr(svc, "emit_plugin_changed", lambda result, plugin: calls.append((plugin, result.get("ui"))))
    svc._watcher_suppress_refs = 0
    svc._suppress_watcher_until = 0.0
    try:
        assert svc._do_single_reload(name, "ui")["ui"]
        assert title() == "legacy"
        svc._start_plugin_watcher()
        qtbot.waitUntil(ready.is_set, timeout=5000)
        svc._watcher_baseline_until = 0
        primary.parent.mkdir()
        write_text_keep_eol(primary, source("canonical"))
        qtbot.waitUntil(lambda: title() == "canonical", timeout=6000)
        current = len(calls)
        write_text_keep_eol(primary, "def register_ui(")
        qtbot.waitUntil(lambda: len(calls) > current, timeout=6000)
        assert title() == "canonical"
        write_text_keep_eol(primary, source("repaired"))
        qtbot.waitUntil(lambda: title() == "repaired", timeout=6000)
        shutil.rmtree(primary.parent)
        qtbot.waitUntil(lambda: title() == "legacy", timeout=6000)
    finally:
        svc._stop_plugin_watcher()
        registry.unload_plugin(name)
