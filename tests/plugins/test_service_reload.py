"""经两个真实插件的 SDK 入口观察依赖启停、注册失败、覆盖和回收。"""

import json

import pytest

from drifox_zero.capabilities.pool import CapabilityDenied
from drifox_zero.capabilities.registry import CapabilityRegistry
from plugins.tool_runtime.loaders import plugin_tool_loader as tools
from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from plugins.tool_runtime.toolkit.registry import ToolRegistry
from tools.eol_guard import write_text_keep_eol as write

SERVICE = "service.data-store:read"


@pytest.mark.parametrize("component", ["ui", "tools"])
@pytest.mark.parametrize("event", ["component", "new"])
def test_sdk_service_reload(plugin_reload_host, monkeypatch, component, event):
    pm, host = plugin_reload_host
    host._agent_manager = None
    ui = UIPluginRegistry()
    reg = CapabilityRegistry()
    root = pm._SYSTEM_PLUGIN_DIR
    watcher = tools.PluginToolWatcher(ToolRegistry(), roots=[root])
    monkeypatch.setattr(tools, "ensure_plugin_tool_watcher", lambda: watcher)
    monkeypatch.setattr(UIPluginRegistry, "_instance", ui)
    monkeypatch.setattr(CapabilityRegistry, "_instance", reg)
    calls = []

    def record(n):
        def observe(value):
            calls.append((value, ui._load_lock._is_owned(), watcher._scan_lock.locked()))

        # 退役后只能调用初始化时取得的释放函数，不能再调用已撤权的读取入口。
        observe(n)
        return lambda: observe(-n)

    monkeypatch.setattr("plugins.extension_host.capabilities.resolve._resolve_host", lambda *args: None)
    surface = "ui" if component == "ui" else "tool"
    reg.register("session.read", lambda _: record, surface=surface)
    monkeypatch.setattr("drifox_zero.capabilities.bootstrap.ensure_registered", lambda _: None)

    def load(name, code):
        path = root / name
        manifest = path / ".drifox-plugin/plugin.json"
        manifest.parent.mkdir(parents=True, exist_ok=True)
        write(manifest, json.dumps({"name": name, "api_version": 2, "capabilities": [SERVICE, "session.read"]}))
        entry = path / component / ("__init__.py" if component == "ui" else "entry.py")
        entry.parent.mkdir(exist_ok=True)
        registration = "def register_ui(registry):" if component == "ui" else "def register(registry):"
        source = f"from drifox_zero.sdk import pool_for\n{registration}\n    pool = pool_for()\n"
        source += f"    cid = {SERVICE!r}\n"
        if component == "tools":
            source += (
                f"    registry.register({name.replace('-', '_')!r}, "
                "{'description':'probe','parameters':{'type':'object','properties':{}}}, "
                "impl=lambda: pool, danger='safe')\n"
            )
        write(entry, source + code)
        if event == "new":
            return host._do_single_reload(host._NEW_PLUGIN_SENTINEL, name)[component]
        return host._do_single_reload(name, component)[component]

    def publish(n, broken=False):
        code = f"    pool.provide(cid, lambda: {n})\n"
        if broken:
            code += "    raise RuntimeError('broken registration')\n"
        return load("data-store", code)

    loader = ui if component == "ui" else watcher
    try:
        assert load(
            "reader",
            """
    def start(ready):
        record = ready['session.read']
        n = ready[cid]()
        return record(n)
    pool.inject([cid, 'session.read'], start)
""",
        )
        assert not calls
        assert publish(1)
        reader = reg.build_pool(plugin="reader", host=None, surface=surface)
        saved = reader[SERVICE]
        assert saved() == 1
        assert not publish(2, broken=True)
        assert reader[SERVICE]() == 1
        assert pm.runtime_snapshot("data-store")["components"][component] == "retained"
        assert publish(3)
        assert reader[SERVICE]() == 3
        assert pm.runtime_snapshot("data-store")["state"] == "active"
        with pytest.raises(CapabilityDenied):
            saved()
        loader.unload_plugin("data-store")
        assert reader.status(SERVICE) == "unavailable"
        assert publish(4)
        assert reader[SERVICE]() == 4
        expected = [1, -1, 1, -1, 3, -3, 4] if component == "ui" else [1, -1, 3, -3, 4]
        assert calls == [(n, False, False) for n in expected]
        loader.unload_plugin("reader")
        assert calls[-1][0] == -4 and not reg._effects
        assert reader.status(SERVICE) == "disposed"
    finally:
        for plugin in ("reader", "data-store"):
            loader.unload_plugin(plugin)
        reg.clear()
