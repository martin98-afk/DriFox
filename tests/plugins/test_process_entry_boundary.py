"""独立进程插件附带的宿主入口不能在启动扫描、热更新或清单写坏时执行。"""

import pytest

from plugins.conversation_engine.loaders import provider_loader
from plugins.tool_runtime.loaders import plugin_tool_loader as tools
from tools.eol_guard import write_text_keep_eol as write


@pytest.mark.parametrize("manifest", ['{"service_process":{}}', '{"ui_worker":null}', '{"ui_process":{}}', "{"])
@pytest.mark.parametrize("component", ["tools", "providers", "model_adapters"])
def test_process_extras_never_execute(tmp_path, component, manifest):
    path = tmp_path / component / "hook.py"
    path.parent.mkdir()
    marker = tmp_path / "ran"
    write(path, f"from pathlib import Path\nPath({str(marker)!r}).touch()\ndef register(registry): pass\n")
    spec = tmp_path / ".drifox-plugin/plugin.json"
    spec.parent.mkdir()
    write(spec, manifest)
    if component == "tools":
        module = tools._load_module("isolated-extra", path)
    elif component == "providers":
        from drifox_zero.capabilities.scope import PluginScope

        module = provider_loader._load_module("isolated-extra", path, scope=PluginScope("isolated-extra", "runtime"))
    else:
        from plugins.extension_host.loaders.runtime_component_loader import RuntimeComponentLoader

        assert not RuntimeComponentLoader(component, object())._load_module(path, "isolated-extra", "user")
        module = None
    assert not marker.exists()
    assert module is None


@pytest.mark.parametrize("kind", ["user", "claude"])
def test_strict_service_policy_applies_on_discovery_and_cache_restore(tmp_path, monkeypatch, kind):
    from plugins.extension_host.managers.plugin_manager import PluginManager

    manager = PluginManager.__new__(PluginManager)
    manager._plugins = {}
    folder = tmp_path / "sample"
    manifest = folder / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    (folder / "services").mkdir()
    write(folder / "services/__init__.py", "raise AssertionError()")
    write(manifest, '{"name":"sample","type":"system"}')
    monkeypatch.delenv("DRIFOX_REQUIRE_ISOLATED_SERVICES", raising=False)
    legacy = manager._scan_one_plugin_dir(folder, kind, activate=False)
    assert legacy is not None and not legacy.load_blocked
    monkeypatch.setenv("DRIFOX_REQUIRE_ISOLATED_SERVICES", "1")
    blocked = manager._scan_one_plugin_dir(folder, kind, activate=False)
    assert blocked is not None and blocked.load_blocked and "service_process" in blocked.grant_reason
    cached = manager._plugin_info_from_cached(
        dict(name="sample", manifest=legacy.manifest, path=str(folder), plugin_type=kind)
    )
    assert cached is not None and cached.load_blocked
    system = manager._scan_one_plugin_dir(folder, "system", activate=False)
    assert system is not None and not system.load_blocked
    write(manifest, '{"name":"sample","service_process":{"actions":["read"]}}')
    isolated = manager._scan_one_plugin_dir(folder, kind, activate=False)
    assert isolated is not None and not isolated.load_blocked
    monkeypatch.setenv("DRIFOX_REQUIRE_ISOLATED_SERVICES", "wasi")
    cached = manager._plugin_info_from_cached(
        dict(name="sample", manifest=isolated.manifest, path=str(folder), plugin_type=kind)
    )
    assert cached is not None and cached.load_blocked and "WASI" in cached.grant_reason
    write(manifest, '{"name":"sample","service_process":{"actions":["read"],"sandbox":"wasi"}}')
    strong = manager._scan_one_plugin_dir(folder, kind, activate=False)
    assert strong is not None and not strong.load_blocked


def test_switch_to_process_withdraws_existing_tool(plugin_reload_host):
    pm, _ = plugin_reload_host
    root = pm._SYSTEM_PLUGIN_DIR / "process-switch"
    manifest = root / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    write(manifest, '{"name":"process-switch","capabilities":[]}')
    entry = root / "tools/probe.py"
    entry.parent.mkdir()
    write(
        entry,
        "def register(registry):\n"
        "    registry.register('switch_probe', {'description':'probe','parameters':"
        "{'type':'object','properties':{}}}, impl=lambda: 1, danger='safe')\n",
    )
    watcher = tools.PluginToolWatcher(tools.ToolRegistry(), roots=[pm._SYSTEM_PLUGIN_DIR])
    try:
        assert pm.rescan_plugin(root.name)
        assert watcher.reload_plugin(root.name)
        assert watcher._registry.get("switch_probe") is not None
        write(manifest, '{"name":"process-switch","service_process":{"actions":["read"]}}')
        assert pm.rescan_plugin(root.name)
        assert watcher.reload_plugin(root.name)
        assert watcher._registry.get("switch_probe") is None
    finally:
        watcher.unload_plugin(root.name)
