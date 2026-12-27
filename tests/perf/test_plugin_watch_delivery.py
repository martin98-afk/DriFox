"""真实 watchfiles → Qt → 宿主扫描 → 工具注册表。目录和用户数据均隔离。"""

import json
from time import perf_counter

import pytest

from plugins.tool_runtime.loaders import plugin_tool_loader as tools
from plugins.tool_runtime.toolkit.registry import ToolRegistry
from tools.eol_guard import write_text_keep_eol

SOURCE = """def register(registry):
    registry.register('live_entry', {'description': 'bench', 'parameters': {'type': 'object', 'properties': {}}},
                      impl=lambda: VERSION, danger='safe')
"""


@pytest.mark.perf
def test_actual_watcher_last_save_and_bad_source(plugin_reload_host, tmp_path, qtbot, monkeypatch):
    pytest.importorskip("watchfiles")
    pm, svc = plugin_reload_host
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    name = "delivery-test"
    root = pm._SYSTEM_PLUGIN_DIR / name
    manifest = root / ".drifox-plugin" / "plugin.json"
    manifest.parent.mkdir(parents=True)
    write_text_keep_eol(manifest, json.dumps({"name": name, "capabilities": []}))
    source = root / "tools" / "entry.py"
    source.parent.mkdir()
    write_text_keep_eol(source, SOURCE + "VERSION = 0")
    registry = ToolRegistry()
    watcher = tools.PluginToolWatcher(registry, roots=[pm._SYSTEM_PLUGIN_DIR])
    monkeypatch.setattr(tools, "ensure_plugin_tool_watcher", lambda: watcher)
    monkeypatch.setattr(svc, "_trigger_plugin_changed_hook", lambda *args: None)
    monkeypatch.setattr(svc, "_replay_pending_config_cards", lambda: None)
    assert svc._do_single_reload(name, "tools")["tools"]
    events, delays = [], []
    svc.plugin_changed.connect(events.append)
    svc._start_plugin_watcher()
    svc._watcher_baseline_until = 0.0
    svc._suppress_watcher_until = 0.0
    svc._watcher_suppress_refs = 0
    try:
        # 原生后端没有 ready 信号。隔离目录重复写入直至收到首个事件，首拍不计时。
        for _ in range(20):
            write_text_keep_eol(source, SOURCE + "VERSION = 0")
            qtbot.wait(300)
            if events:
                break
        assert events, "监听器在启动超时前没有交付文件事件"
        for version in (1, 2, 3):
            start = perf_counter()
            write_text_keep_eol(source, SOURCE + f"VERSION = {version}")
            qtbot.waitUntil(lambda: registry.get("live_entry").impl() == version, timeout=4000)
            delays.append((perf_counter() - start) * 1000)
        # 一串紧邻保存只关心最后一份完整文件。至少比逐次执行更少，容许慢文件系统跨批。
        events.clear()
        for version in range(10, 22):
            write_text_keep_eol(source, SOURCE + f"VERSION = {version}")
        qtbot.waitUntil(lambda: registry.get("live_entry").impl() == 21, timeout=4000)
        qtbot.wait(300)
        burst_calls = len(events)
        assert 0 < burst_calls < 12 and all(e["tools"] for e in events)
        stable = registry.get("live_entry")
        events.clear()
        write_text_keep_eol(source, "def register(")
        qtbot.waitUntil(lambda: any(not event["tools"] for event in events), timeout=4000)
        assert registry.get("live_entry") is stable
        write_text_keep_eol(source, SOURCE + "VERSION = 4")
        qtbot.waitUntil(lambda: registry.get("live_entry").impl() == 4, timeout=4000)
        source.unlink()
        qtbot.waitUntil(lambda: registry.get("live_entry") is None, timeout=4000)
        assert all(event["_plugin_name"] == name for event in events)
        print(f"watchfiles delivery_ms={[round(ms, 1) for ms in delays]} burst_calls={burst_calls}")
    finally:
        svc._stop_plugin_watcher()
        watcher.unload_plugin(name)
