"""Invalid implementation manifests must not revoke a live distribution generation."""

from copy import deepcopy
import json

import pytest

from drifox_zero import distribution, manager
from drifox_zero.capabilities import registry
from drifox_zero.capabilities.pool import CapabilityDenied
from tools.eol_guard import write_text_keep_eol as write


@pytest.mark.parametrize("full_scan", [False, True])
def test_invalid_contract_manifest_retains_live_grants_but_valid_revoke_does_not(
    plugin_reload_host, monkeypatch, full_scan
):
    pm, _ = plugin_reload_host
    name = "storage_backend"
    root = pm._SYSTEM_PLUGIN_DIR / name
    manifest = root / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    (root / "services").mkdir()
    write(root / "services/__init__.py", "def register_system(pool): pass\n")
    original = deepcopy(distribution.bundled()[name])
    dispatch = "service.foundation:dispatch"
    paths = "service.foundation:paths"
    extra = "service.foundation:settings"
    assert dispatch in original["capabilities"] and paths in original["capabilities"]
    assert extra not in original["capabilities"]
    disabled = set()
    trusted = distribution.trusted_path
    monkeypatch.setattr(distribution, "trusted_path", lambda path: path == root or trusted(path))
    monkeypatch.setattr(registry, "trusted_path", lambda path: path == root or trusted(path))
    monkeypatch.setattr(manager, "get_manager", lambda: pm)
    monkeypatch.setattr(pm, "_get_disabled_set", lambda: disabled)
    # 此测试只注册三项模拟端口，不启动 UI 或引导全量系统服务。
    monkeypatch.setattr(pm, "_unload_plugin_ui", lambda _: None)
    monkeypatch.setattr(pm, "_register_config_schema", lambda *args: None)
    monkeypatch.setattr(pm, "_unregister_config_schema", lambda _: None)
    reg = registry.CapabilityRegistry()
    monkeypatch.setattr(registry.CapabilityRegistry, "_instance", reg)
    def provider(cid):
        return lambda _: lambda: cid

    for cap in (dispatch, paths, extra):
        reg.register(cap, provider(cap), owner="foundation", surface="runtime")

    def scan():
        if full_scan:
            return pm.rescan(force=True, load_ui=False)
        return pm.rescan_plugin(name)

    def save(data):
        write(manifest, json.dumps(data))
        return scan()

    assert save(original)
    info = pm.get_plugin(name)
    pool = reg.build_pool(surface="runtime", host=None, plugin=name, declared={dispatch, paths})
    old_dispatch, old_paths = pool[dispatch], pool[paths]
    assert old_dispatch() == dispatch and old_paths() == paths
    invalid = deepcopy(original)
    invalid["capabilities"] = [extra]
    save(invalid)
    assert pm.get_plugin(name) is info
    assert "manifest" in pm.runtime_snapshot(name)["issues"]
    assert old_dispatch() == dispatch and old_paths() == paths
    assert reg.resolve_declared(name, runtime=True) == frozenset(original["capabilities"])
    with pytest.raises(CapabilityDenied):
        reg.build_pool(surface="runtime", host=None, plugin=name, declared={extra})[extra]

    repaired = deepcopy(original)
    repaired["capabilities"].remove(paths)
    assert save(repaired)
    assert pm.get_plugin(name) is not info
    assert old_dispatch() == dispatch
    with pytest.raises(CapabilityDenied):
        old_paths()
    # Invalid edit after a valid revocation cannot restore earlier privileges.
    save(invalid)
    with pytest.raises(CapabilityDenied):
        old_paths()
    assert old_dispatch() == dispatch
    # An explicit disable must still revoke the retained generation while the file is invalid.
    disabled.add(name)
    scan()
    with pytest.raises(CapabilityDenied):
        old_dispatch()
    # Repair and reenable allows a new handle, never resurrects the retired one.
    disabled.clear()
    assert save(repaired)
    assert reg.build_pool(surface="runtime", host=None, plugin=name, declared={dispatch})[dispatch]() == dispatch
    with pytest.raises(CapabilityDenied):
        old_dispatch()
    newest = reg.build_pool(surface="runtime", host=None, plugin=name, declared={dispatch})[dispatch]
    manifest.unlink()
    scan()
    assert pm.get_plugin(name) is None
    with pytest.raises(CapabilityDenied):
        newest()
