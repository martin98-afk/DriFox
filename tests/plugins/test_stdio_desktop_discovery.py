"""桌面发现只识别跨语言服务声明，入口内容由进程候选代验证。"""

import json

import pytest

from tools.eol_guard import write_text_keep_eol as write


def _plugin(root, name, **extra):
    folder = root / name
    manifest = folder / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    spec = dict(name=name, api_version=2, components={"services": True}, capabilities=[f"service.{name}:ping"])
    write(manifest, json.dumps({**spec, **extra}))
    entry = folder / "services/main.mjs"
    entry.parent.mkdir()
    write(entry, 'export const ping = () => "pong"')
    return entry


def _process(**options):
    return {"actions": ["ping"], "stdio": {"runtime": "node", "entry": "main.mjs"}, **options}


def test_stdio_discovery_cache_and_targeted_rescan(plugin_reload_host, monkeypatch):
    pm, _ = plugin_reload_host
    monkeypatch.setenv("DRIFOX_REQUIRE_ISOLATED_SERVICES", "1")
    _plugin(pm._SYSTEM_PLUGIN_DIR, "host-marker")
    entry = _plugin(pm._app_data_dir / "plugins", "worker-demo", service_process=_process())
    ui = entry.parents[1] / "ui/__init__.py"
    ui.parent.mkdir()
    write(ui, "raise AssertionError()")
    pm._plugins, _ = pm._scan_selected_plugins()
    original = pm.get_plugin("worker-demo")
    assert original.components == {"services": True}
    assert not original.load_blocked
    pm._save_discovery_cache()
    pm._plugins.clear()
    assert pm._try_load_from_discovery_cache()
    cached = pm.get_plugin("worker-demo")
    assert cached is not original and cached.components == original.components and not cached.load_blocked

    # 同路径两次替换之间收到删除事件，不能把服务从组件集合中撤下。
    entry.unlink()
    assert pm.rescan_plugin("worker-demo")
    selected = pm.get_plugin("worker-demo")
    assert selected is not cached and selected.runtime is cached.runtime
    assert selected.components == {"services": True}
    assert pm.component_is_current(selected, "services")
    write(entry, 'export const ping = () => "new"')
    assert pm.rescan_plugin("worker-demo") and pm.get_plugin("worker-demo").components == selected.components


@pytest.mark.parametrize("options", [{}, {"sandbox": "wasi"}])
def test_stdio_cannot_satisfy_wasi_policy(plugin_reload_host, monkeypatch, options):
    pm, _ = plugin_reload_host
    monkeypatch.setenv("DRIFOX_REQUIRE_ISOLATED_SERVICES", "wasi")
    root = pm._app_data_dir / "plugins"
    folder = _plugin(root, "worker-demo", service_process=_process(**options)).parents[1]
    info = pm._scan_one_plugin_dir(folder, "user", activate=False)
    assert info.load_blocked and "WASI" in info.grant_reason
    cached = pm._plugin_info_from_cached(pm._serialize_plugin_info(info))
    assert cached.load_blocked and "WASI" in cached.grant_reason


@pytest.mark.parametrize("options", [{}, {"service_process": {"actions": ["ping"]}}])
def test_other_services_still_need_python_entry(plugin_reload_host, options):
    pm, _ = plugin_reload_host
    folder = _plugin(pm._SYSTEM_PLUGIN_DIR, "other-demo", **options).parents[1]
    info = pm._scan_one_plugin_dir(folder, "system", activate=False)
    assert not info.has_component("services")
