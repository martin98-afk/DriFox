"""运行时组件重载的来源、覆盖关系、选择与模块寿命。"""

import json
import sys

import pytest

from app.plugins.loaders import runtime_component_loader as runtime
from app.plugins.registries.loop_policy_registry import LoopPolicyRegistry
from tools.eol_guard import write_text_keep_eol


def _entry(root, name, key, version=1, *, folder=None, filename="entry", component="loop_policies"):
    directory = root / (folder or name)
    manifest = directory / ".drifox-plugin" / "plugin.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    write_text_keep_eol(manifest, json.dumps({"name": name, "capabilities": []}))
    path = directory / component / f"{filename}.py"
    path.parent.mkdir(exist_ok=True)
    write_text_keep_eol(
        path,
        f"class Item:\n    id = {key!r}\n    version = {version!r}\n"
        "def register(registry):\n    registry.register(Item())\n",
    )
    return path


@pytest.fixture
def isolated(plugin_reload_host, monkeypatch):
    pm, svc = plugin_reload_host
    roots = [pm._SYSTEM_PLUGIN_DIR, pm._app_data_dir / "plugins"]
    monkeypatch.setattr(runtime, "_root_kind", lambda path: "user" if path == roots[1] else "system")
    reg = LoopPolicyRegistry()
    loader = runtime.RuntimeComponentLoader("loop_policies", reg)
    monkeypatch.setattr(runtime, "ensure_loop_policy_watcher", lambda: runtime._RuntimeWatcher(loader, "loop_policies"))
    yield pm, svc, roots, loader, reg
    for source in tuple(loader._sources):
        loader.unload_plugin(source.removeprefix("plugin:"))


def test_same_id_reload_keeps_explicit_selection_and_deletion_falls_back(isolated):
    _, _, (root, _), loader, reg = isolated
    _entry(root, "rt-base", "default")
    _entry(root, "rt-extra", "custom")
    loader.scan_roots([root])
    assert reg.set_active("custom")
    file = _entry(root, "rt-extra", "custom", 2)
    assert loader.reload_plugin("rt-extra")
    assert reg.get_active().id == "custom" and reg.get_active().version == 2
    file.unlink()
    assert loader.reload_plugin("rt-extra")
    assert reg.get_active().id == "default"


@pytest.mark.parametrize("component", ["storages", "hook_policies"])
def test_non_default_implementation_remains_active(plugin_reload_host, component):
    from app.plugins.registries.hook_policy_registry import HookPolicyRegistry
    from app.plugins.registries.storage_registry import StorageRegistry

    pm, _ = plugin_reload_host
    root = pm._SYSTEM_PLUGIN_DIR
    reg = StorageRegistry() if component == "storages" else HookPolicyRegistry()
    loader = runtime.RuntimeComponentLoader(component, reg)
    try:
        _entry(root, "rt-choice", "choice", component=component)
        loader.scan_roots([root])
        assert reg.set_active("choice")
        _entry(root, "rt-choice", "choice", 2, component=component)
        assert loader.reload_plugin("rt-choice")
        assert reg.get_active().id == "choice" and reg.get_active().version == 2
    finally:
        loader.unload_plugin("rt-choice")


def test_manifest_alias_controls_scan_reload_disable_and_cleanup(isolated, monkeypatch):
    pm, svc, (root, _), loader, reg = isolated
    path = _entry(root, "rt-name", "choice", folder="rt-folder")
    pm.note_discovery_path("system", "rt-name", path.parent.parent)
    assert pm.rescan_plugin("rt-name")
    assert loader.scan_roots([root]) == {"rt-name"}
    _entry(root, "rt-name", "choice", 2, folder="rt-folder")
    assert svc._reload_single_plugin("rt-name", "loop_policies")["loop_policies"]
    assert reg.policies()["choice"].version == 2
    assert reg._policies["choice"][1] == "plugin:rt-name"
    monkeypatch.setattr(pm, "is_enabled", lambda name: name != "rt-name")
    assert loader.reload_plugin("rt-name")
    assert not reg.policies() and "drifox_rt_loop_policies_rt-name_entry" not in sys.modules
    assert not loader.scan_roots([root])


def test_similar_names_do_not_unload_siblings(isolated):
    _, _, (root, _), loader, reg = isolated
    _entry(root, "rt-name", "one")
    _entry(root, "rt-name_more", "two")
    loader.scan_roots([root])
    key = reg.policies()["two"].__module__
    module = sys.modules[key]
    loader.unload_plugin("rt-name")
    assert sys.modules.get(key) is module


def test_cross_root_restoration_only_executes_the_displaced_entry(isolated, monkeypatch):
    _, _, roots, loader, reg = isolated
    system, user = roots
    _entry(system, "rt-base", "shared")
    _entry(system, "rt-neighbor", "unrelated")
    _entry(user, "rt-extra", "shared", 2)
    loader.scan_roots(roots)
    calls = []
    original = runtime.RuntimeComponentLoader._load_module

    def trace(self, path, plugin, kind):
        calls.append(plugin)
        return original(self, path, plugin, kind)

    monkeypatch.setattr(runtime.RuntimeComponentLoader, "_load_module", trace)
    _entry(user, "rt-extra", "shared", 3)
    assert loader.reload_plugin("rt-extra")
    assert calls == ["rt-extra"] and reg.policies()["shared"].version == 3
    _entry(system, "rt-base", "shared", 4)
    assert loader.reload_plugin("rt-base")
    assert reg.policies()["shared"].version == 3
    calls.clear()
    loader.unload_plugin("rt-extra")
    assert calls == ["rt-base"] and reg.policies()["shared"].version == 4


def test_invalid_target_cannot_load_outside_root(isolated):
    _, _, (root, _), loader, reg = isolated
    root.mkdir(parents=True)
    loader.scan_roots([root])
    _entry(root.parent, "rt-outside", "unexpected")
    assert not loader.reload_plugin("../rt-outside")
    assert not reg.policies()
