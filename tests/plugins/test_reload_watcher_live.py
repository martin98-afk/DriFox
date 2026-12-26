"""隔离的 watchfiles → Qt → 宿主 → 磁盘工具链，覆盖连续保存与静默恢复。"""

import threading
import time

import watchfiles

from app.plugins.loaders import plugin_tool_loader
from app.tools.registry import ToolRegistry
from tools.eol_guard import write_text_keep_eol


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
    monkeypatch.setattr(svc, "emit_plugin_changed", lambda result, plugin: calls.append(
        (plugin, result["tools"], threading.current_thread())
    ))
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
        "app.core.services.plugin_host_service.QTimer.singleShot", lambda delay, task: outstanding.append(task)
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
