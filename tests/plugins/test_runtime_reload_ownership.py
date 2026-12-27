"""运行时组件重载的来源、覆盖关系、选择与模块寿命。"""

import json
import sys

import pytest

from plugins.extension_host.loaders import runtime_component_loader as runtime
from plugins.conversation_engine.registries.loop_policy_registry import LoopPolicyRegistry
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
    from plugins.conversation_engine.registries.hook_policy_registry import HookPolicyRegistry
    from plugins.session_storage.registries.storage_registry import StorageRegistry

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


def test_restoring_one_id_keeps_live_sibling_from_same_module(isolated):
    _, _, (system, user), loader, reg = isolated
    entry = _entry(system, "rt-multi", "shared")
    write_text_keep_eol(
        entry, entry.read_text() + '    other = Item()\n    other.id = "neighbor"\n    registry.register(other)\n'
    )
    _entry(user, "rt-override", "shared", 2)
    loader.scan_roots([system, user])
    neighbor = reg.policies()["neighbor"]
    module = sys.modules[neighbor.__module__]
    assert reg.policies()["shared"].version == 2
    loader.unload_plugin("rt-override")
    assert reg.policies()["neighbor"] is neighbor
    assert reg.policies()["shared"].version == 1
    assert sys.modules[neighbor.__module__] is module
    assert not module.__drifox_runtime_scope__.closed


def test_replaced_module_loses_scope_until_restored(isolated):
    _, _, (system, user), loader, reg = isolated
    _entry(system, "rt-first", "shared")
    loader.scan_roots([system, user])
    original = sys.modules[reg.policies()["shared"].__module__]
    path = _entry(user, "rt-user", "shared", 2)
    write_text_keep_eol(path, path.read_text() + '    raise ValueError("oops")\n')
    assert not loader.reload_plugin("rt-user")
    assert not original.__drifox_runtime_scope__.closed
    _entry(user, "rt-user", "shared", 3)
    assert loader.reload_plugin("rt-user")
    assert original.__drifox_runtime_scope__.closed
    assert original.__name__ not in sys.modules
    loader.unload_plugin("rt-user")
    assert reg.policies()["shared"].version == 1
    assert sys.modules[original.__name__] is not original


def test_module_name_collision_preserves_both_owners(isolated):
    _, _, (system, _), loader, reg = isolated
    _entry(system, "rt-test", "one", filename="more_entry")
    _entry(system, "rt-test_more", "two", filename="entry")
    loader.scan_roots([system])
    one, two = (sys.modules[reg.policies()[name].__module__] for name in ("one", "two"))
    assert one is not two
    assert loader.reload_plugin("rt-test")
    assert sys.modules[two.__name__] is two and not two.__drifox_runtime_scope__.closed
    loader.unload_plugin("rt-test_more")
    assert one.__name__ in sys.modules


def test_failed_cold_entry_does_not_claim_slot_or_leak_registration(isolated):
    _, _, (system, _), loader, reg = isolated
    bad = _entry(system, "rt-broken", "shared", 1)
    write_text_keep_eol(bad, bad.read_text() + '    raise ValueError("partial")\n')
    _entry(system, "rt-working", "shared", 2)
    assert loader.scan_roots([system]) == {"rt-working"}
    assert reg.policies()["shared"].version == 2
    loader.unload_plugin("rt-working")
    assert not reg.policies()


def test_broken_lower_priority_recovery_does_not_publish_partial_entry(isolated):
    _, _, (system, user), loader, reg = isolated
    path = _entry(system, "rt-lower", "shared")
    _entry(user, "rt-higher", "shared", 3)
    loader.scan_roots([system, user])
    write_text_keep_eol(path, path.read_text() + '    raise ValueError("partial")\n')
    loader.unload_plugin("rt-higher")
    assert not reg.policies()
    assert "shared" not in loader._occupied
    _entry(system, "rt-lower", "shared", 4)
    assert loader.reload_plugin("rt-lower")
    assert reg.policies()["shared"].version == 4


def test_runtime_module_does_not_replace_an_existing_alternate_key(isolated, monkeypatch):
    _, _, (system, _), loader, reg = isolated
    name = "rt-collision"
    path = _entry(system, name, "shared")
    key = f"drifox_rt_loop_policies_{name}_{path.stem}"
    foreign = {key: object(), f"{key}@{len(name)}": object()}
    for k, module in foreign.items():
        monkeypatch.setitem(sys.modules, k, module)
    loader.scan_roots([system])
    assert reg.policies()["shared"].__module__ not in foreign
    loader.unload_plugin(name)
    assert all(sys.modules[k] is module for k, module in foreign.items())


def test_failed_trial_never_overwrites_a_concurrent_module(isolated, monkeypatch):
    _, _, (system, _), loader, reg = isolated
    _entry(system, "rt-changed", "shared")
    loader.scan_roots([system])
    old = reg.policies()["shared"]
    key = old.__module__
    foreign = object()

    def replace_in_flight(*args, **kwargs):
        sys.modules[key] = foreign
        raise RuntimeError("concurrent change")

    monkeypatch.setattr(LoopPolicyRegistry, "register", replace_in_flight)
    try:
        assert not loader.reload_plugin("rt-changed")
        assert reg.policies()["shared"] is old
        assert sys.modules.get(key) is foreign
    finally:
        sys.modules.pop(key, None)


def test_adapter_warmup_recovers_external_override_without_reimport(plugin_reload_host, monkeypatch):
    from plugins.conversation_engine.registries.model_adapter_registry import ModelAdapterRegistry

    pm, _ = plugin_reload_host
    root = pm._SYSTEM_PLUGIN_DIR
    for name in ("left", "right"):
        _entry(root, name, name, component="model_adapters")
        assert pm.rescan_plugin(name)
    reg = ModelAdapterRegistry()
    loader = runtime.RuntimeComponentLoader("model_adapters", reg)
    monkeypatch.setattr(runtime, "_persistent_loader", lambda _: loader)
    monkeypatch.setattr(runtime, "_plugin_roots", lambda: [root])
    monkeypatch.setattr(runtime, "_warmup_component_stamps", {})
    monkeypatch.setattr(runtime, "_warmup_component_done", {})
    warm = runtime.warmup_component
    try:
        assert warm("model_adapters") == {"left", "right"}
        original = reg.adapters()
        monkeypatch.setattr(loader, "scan_roots", lambda *_: pytest.fail("不应重新扫描"))
        monkeypatch.setattr(loader, "_load_module", lambda *_: pytest.fail("不应重新导入"))
        override = type("Override", (), {"id": "left"})()
        reg.register(override, source="plugin:override")
        assert warm("model_adapters") is None
        assert reg.adapters()["left"] is override
        reg.unregister_source("plugin:override")
        assert warm("model_adapters") is None
        assert reg.adapters() == original
        reg.register(override, source="plugin:override")
        reg.unregister_source("plugin:override")
        monkeypatch.setattr(loader, "_enabled", lambda name: name != "left")
        assert warm("model_adapters") is None
        assert reg.adapters() == {"right": original["right"]}
        loader.unload_plugin("left")
        assert warm("model_adapters") is None
        assert "left" not in reg.adapters()
    finally:
        loader.unload_plugin("left")
        loader.unload_plugin("right")


def test_failed_warmup_can_retry_without_resetting_other_components(monkeypatch):
    loader = runtime.RuntimeComponentLoader("loop_policies", LoopPolicyRegistry())
    monkeypatch.setattr(runtime, "_persistent_loader", lambda _: loader)
    monkeypatch.setattr(runtime, "_warmup_component_stamps", {})
    monkeypatch.setattr(runtime, "_warmup_component_done", {})
    calls = []

    def scan():
        calls.append(True)
        if len(calls) == 1:
            raise OSError("transient read failure")
        return {"ready"}

    monkeypatch.setattr(loader, "scan_roots", scan)
    with pytest.raises(OSError):
        runtime.warmup_component("loop_policies")
    assert runtime.warmup_component("loop_policies") == {"ready"}
    assert runtime.warmup_component("loop_policies") is None
    assert len(calls) == 2


def test_warmup_notification_belongs_to_one_loader_generation(monkeypatch):
    import threading

    old, new = (runtime.RuntimeComponentLoader("loop_policies", LoopPolicyRegistry()) for _ in range(2))
    current = old
    monkeypatch.setattr(runtime, "_persistent_loader", lambda _: current)
    monkeypatch.setattr(runtime, "_warmup_component_stamps", {})
    monkeypatch.setattr(runtime, "_warmup_component_done", {})
    started = [threading.Event(), threading.Event()]
    release = [threading.Event(), threading.Event()]

    def scan(index):
        started[index].set()
        assert release[index].wait(5)
        return set()

    monkeypatch.setattr(old, "scan_roots", lambda: scan(0))
    monkeypatch.setattr(new, "scan_roots", lambda: scan(1))
    first, second = [threading.Thread(target=runtime.warmup_component, args=("loop_policies",)) for _ in range(2)]
    try:
        first.start()
        assert started[0].wait(3)
        current = new
        second.start()
        assert started[1].wait(3)
        release[0].set()
        first.join(3)
        assert not first.is_alive()
        assert not runtime._warmup_component_done["loop_policies"].is_set()
    finally:
        for event in release:
            event.set()
        for thread in (first, second):
            if thread.ident is not None:
                thread.join(3)
    assert runtime._warmup_component_done["loop_policies"].is_set()
