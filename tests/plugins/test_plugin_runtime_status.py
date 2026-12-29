"""宿主只报告实际发生的装卸；重载返回字典仍只表达窗口刷新意图。"""

import json
from types import SimpleNamespace

import pytest

from drifox_zero.kernel import get_reloader_registry
from tools.eol_guard import write_text_keep_eol as write

NAME = "runtime-demo"


def install(pm, *components, **options):
    root = pm._SYSTEM_PLUGIN_DIR / NAME
    manifest = root / ".drifox-plugin" / "plugin.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    write(manifest, json.dumps({"name": NAME, **options}))
    for component in components:
        (root / component).mkdir(exist_ok=True)
        if component == "ui":
            write(root / "ui/__init__.py", "def register_ui(reg): pass")
    assert pm.rescan_plugin(NAME)
    return manifest


def test_receipts_are_distinct_from_enable_intent_and_refresh_flags(plugin_reload_host):
    pm, host = plugin_reload_host
    install(pm, "agents", "commands", "skills")
    reg = get_reloader_registry()
    reg.register("agents", lambda ctx: 0)
    reg.register("skills", lambda ctx: True)
    reg.register("commands", lambda ctx: False)
    assert pm.runtime_snapshot(NAME)["state"] == "discovered"
    host._reload_single_plugin(NAME, "__manifest__")
    snap = pm.runtime_snapshot(NAME)
    assert snap["enabled"] and snap["state"] == "degraded"
    assert snap["components"] == {"agents": "active", "commands": "failed", "skills": "active"}
    snap["components"].clear()
    host._reload_single_plugin(NAME, "skills")
    assert pm.runtime_snapshot(NAME)["components"]["commands"] == "failed"
    reg.register("commands", lambda ctx: True)
    host._reload_single_plugin(NAME, "commands")
    assert pm.runtime_snapshot(NAME)["state"] == "active"
    assert not pm.runtime_snapshot(NAME)["issues"]


def test_error_does_not_expose_exception_data_and_can_recover(plugin_reload_host):
    pm, host = plugin_reload_host
    manifest = install(pm, "skills")
    reg = get_reloader_registry()

    def fail(ctx):
        raise ValueError("private plugin arguments")

    reg.register("skills", fail)
    host._reload_single_plugin(NAME, "skills")
    snap = pm.runtime_snapshot(NAME)
    assert snap["state"] == "failed" and "ValueError" in snap["issues"]["skills"]
    assert "private" not in repr(snap)
    reg.register("skills", lambda ctx: True)
    host._reload_single_plugin(NAME, "skills")
    write(manifest, "{")
    host._reload_single_plugin(NAME, "__manifest__")
    snap = pm.runtime_snapshot(NAME)
    assert snap["state"] == "degraded" and "manifest" in snap["issues"]
    write(manifest, json.dumps({"name": NAME}))
    host._reload_single_plugin(NAME, "__manifest__")
    assert pm.runtime_snapshot(NAME)["state"] == "active"
    manifest.unlink()
    host._reload_single_plugin(NAME, "__manifest__")
    assert pm.runtime_snapshot(NAME) is None
    install(pm, "skills")
    assert pm.runtime_snapshot(NAME)["state"] == "discovered"


def test_disabled_component_and_dependency_gate_are_not_failures(plugin_reload_host, monkeypatch):
    pm, host = plugin_reload_host
    manifest = install(pm, "commands", "skills")
    pm._disabled_components_cache = frozenset({f"{NAME}:commands"})
    calls = []
    reg = get_reloader_registry()
    reg.register("commands", lambda ctx: calls.append(ctx.plugin) or True)
    reg.register("skills", lambda ctx: True)
    host._reload_single_plugin(NAME, "__manifest__")
    assert calls == [None]
    snap = pm.runtime_snapshot(NAME)
    assert snap["state"] == "active" and snap["components"]["commands"] == "disabled"
    write(manifest, json.dumps({"name": NAME, "dependencies": {"plugins": {"missing-base": "*"}}}))
    host._reload_single_plugin(NAME, "__manifest__")
    snap = pm.runtime_snapshot(NAME)
    assert snap["enabled"] and snap["state"] == "blocked" and "missing-base" in snap["reason"]
    assert "active" not in snap["components"].values()
    monkeypatch.setattr(pm, "is_enabled", lambda name: False)
    assert pm.runtime_snapshot(NAME)["state"] == "stopped"


def test_late_callback_cannot_overwrite_reentrant_reload(plugin_reload_host):
    pm, host = plugin_reload_host
    install(pm, "skills")
    reg = get_reloader_registry()
    seen = []

    def outer(ctx):
        seen.append(pm.runtime_snapshot(NAME)["state"])
        reg.register("skills", lambda inner: True)
        host._reload_single_plugin(NAME, "skills")
        return False

    reg.register("skills", outer)
    host._reload_single_plugin(NAME, "skills")
    assert seen == ["loading"]
    assert pm.runtime_snapshot(NAME)["state"] == "active"


def test_cleanup_error_does_not_skip_other_resources_or_claim_success(plugin_reload_host, monkeypatch):
    from plugins.extension_host.loaders import legacy_sdk

    pm, host = plugin_reload_host
    install(pm, "skills")
    calls = []
    get_reloader_registry().register("skills", lambda ctx: calls.append(ctx.plugin is None) or True)
    host._reload_single_plugin(NAME, "skills")
    monkeypatch.setattr(pm, "is_enabled", lambda name: False)
    pm.get_plugin(NAME).disabled_by_user = True

    def fail(name):
        raise RuntimeError("failed teardown")

    with monkeypatch.context() as patch:
        patch.setattr(legacy_sdk, "release", fail)
        host._deactivate_instance(pm.get_plugin(NAME))
    assert calls == [False, True]
    snap = pm.runtime_snapshot(NAME)
    assert not snap["enabled"] and snap["state"] == "cleanup_failed" and "legacy_sdk" in snap["issues"]
    host._deactivate_instance(pm.get_plugin(NAME))
    assert pm.runtime_snapshot(NAME)["state"] == "stopped"


def test_cold_ui_queue_checks_all_gates_and_rechecks_at_execution(plugin_reload_host, monkeypatch):
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow as MainWidget
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    pm, _ = plugin_reload_host
    install(pm, "ui", min_host_version="9999.0.0")
    info = pm.get_plugin(NAME)
    monkeypatch.setattr(pm, "get_enabled_plugins", lambda: [info])
    monkeypatch.setattr(UIPluginRegistry, "_instance", UIPluginRegistry())
    queued = []
    window = SimpleNamespace(
        _hold_deferred_for_plugin_load=lambda: None,
        _load_ui_plugins_step=lambda dirs, *args: queued.extend(dirs),
    )
    MainWidget._load_all_ui_plugins(window)
    assert queued == []
    info.version_compatible = True
    MainWidget._load_all_ui_plugins(window)
    assert queued == [(NAME, info.path)]
    calls = []
    monkeypatch.setattr(UIPluginRegistry.get_instance(), "ensure_plugin_loaded", lambda *a: calls.append(a) or False)
    window._UI_PLUGIN_FRAME_BUDGET_MS = float("inf")
    window._load_ui_plugins_step = lambda *a: None
    info.disabled_by_user = True
    MainWidget._load_ui_plugins_step(window, queued, 0, 0)
    assert not calls
    info.disabled_by_user = False
    MainWidget._load_ui_plugins_step(window, queued, 0, 0)
    assert calls == queued
    assert pm.runtime_snapshot(NAME)["state"] == "failed"


@pytest.mark.parametrize("ok", [True, False])
def test_background_fallback_never_touches_qt(plugin_reload_host, monkeypatch, ok):
    import threading

    from plugins.extension_host import host as host_mod

    pm, _ = plugin_reload_host
    install(pm, "ui", "skills")
    calls = []
    monkeypatch.setattr(host_mod, "run_on_main_thread", lambda fn: False)
    monkeypatch.setattr(pm, "_load_plugin_ui", lambda name: calls.append("load"))
    monkeypatch.setattr(pm, "_unload_plugin_ui", lambda name: calls.append("unload"))
    monkeypatch.setattr(pm, "_rescan_plugin_tools", lambda name, enabled: None)
    action = pm._load_plugin_components if ok else pm._unload_plugin_components
    worker = threading.Thread(target=action, args=(NAME,))
    worker.start()
    worker.join(5)
    assert not worker.is_alive() and not calls
    snap = pm.runtime_snapshot(NAME)
    assert "dispatch" in snap["issues"]
    assert snap["state"] == ("failed" if ok else "cleanup_failed")


def test_retry_only_failed_components_and_never_reenable(plugin_reload_host, monkeypatch):
    pm, host = plugin_reload_host
    install(pm, "commands", "skills")
    calls = []
    reg = get_reloader_registry()
    reg.register("commands", lambda ctx: calls.append(ctx.component) or False)
    reg.register("skills", lambda ctx: calls.append(ctx.component) or True)
    host._reload_single_plugin(NAME, "__manifest__")
    monkeypatch.setattr(host, "emit_plugin_changed", lambda result, name, **kw: None)
    reg.register("commands", lambda ctx: calls.append(ctx.component) or True)
    host.retry_plugin(NAME)
    assert calls == ["commands", "skills", "commands"]
    assert pm.runtime_snapshot(NAME)["state"] == "active"
    monkeypatch.setattr(pm, "is_enabled", lambda name: False)
    host.retry_plugin(NAME)
    assert len(calls) == 3


def test_start_services_records_each_result_and_retained_generation(plugin_reload_host, monkeypatch):
    from drifox_zero.loaders import service_loader
    from drifox_zero.capabilities.registry import CapabilityRegistry

    pm, _ = plugin_reload_host
    root = install(pm, "services").parent.parent
    entry = root / "services/__init__.py"
    write(entry, "def register_services(pool): pass")
    pm.rescan_plugin(NAME)
    monkeypatch.setattr(CapabilityRegistry, "_instance", CapabilityRegistry())
    monkeypatch.setattr(service_loader, "ensure_runtime", lambda: None)
    monkeypatch.setattr(service_loader, "ensure_registered", lambda surface: None)
    try:
        assert service_loader.start_services(pm)
        assert pm.runtime_snapshot(NAME)["state"] == "active"
        write(entry, "def register_services(pool): raise ValueError('private')")
        assert not service_loader.start_services(pm, force=True)
        snap = pm.runtime_snapshot(NAME)
        assert snap["components"] == {"services": "retained"}
        assert snap["state"] == "degraded" and "private" not in repr(snap)
        write(entry, "def register_services(pool): pass")
        assert service_loader.start_services(pm, force=True)
        assert pm.runtime_snapshot(NAME)["state"] == "active"
    finally:
        service_loader.stop_services()


def test_hundred_reloads_retire_scopes_and_unload_clears_receipts(plugin_reload_host, monkeypatch):
    from drifox_zero.capabilities.registry import CapabilityRegistry
    from drifox_zero.loaders import service_loader

    pm, host = plugin_reload_host
    root = install(pm, "services").parent.parent
    write(root / "services/__init__.py", "def register_services(pool): pass")
    reg = CapabilityRegistry()
    monkeypatch.setattr(CapabilityRegistry, "_instance", reg)
    monkeypatch.setattr(service_loader, "ensure_registered", lambda surface: None)
    try:
        resources = []
        for _ in range(100):
            assert host._reload_single_plugin(NAME, "services")["services"]
            scopes = reg.runtime_snapshot(NAME)["scopes"]
            assert len(scopes) == 1
            resources.append(scopes[0]["resources"])
        assert len(set(resources)) == 1
        host._deactivate_instance(pm.get_plugin(NAME))
        assert reg.runtime_snapshot(NAME)["scopes"] == []
        assert pm.runtime_snapshot(NAME)["state"] == "discovered"
    finally:
        reg.clear()


def test_previous_failure_does_not_survive_explicit_component_reenable(plugin_reload_host, monkeypatch):
    pm, host = plugin_reload_host
    install(pm, "skills")
    monkeypatch.setattr(host, "emit_plugin_changed", lambda *a, **k: None)
    get_reloader_registry().register("skills", lambda ctx: ctx.plugin is not None)
    pm._disabled_components_cache = frozenset({f"{NAME}:skills"})
    host.on_plugin_component_toggled(NAME, "skills", False)
    assert pm.runtime_snapshot(NAME)["state"] == "cleanup_failed"
    pm._disabled_components_cache = frozenset()
    host.on_plugin_component_toggled(NAME, "skills", True)
    assert pm.runtime_snapshot(NAME)["state"] == "active"


def test_host_observes_already_warmed_components_without_rescanning(plugin_reload_host, monkeypatch):
    from plugins.conversation_engine.registries.context_policy_registry import ContextPolicyRegistry
    from plugins.extension_host.loaders import runtime_component_loader as runtime

    pm, host = plugin_reload_host
    root = install(pm, "context_tiers", "budget_resolvers").parent.parent
    for component in ("context_tiers", "budget_resolvers"):
        write(root / component / "entry.py", "def register(registry): pass")
    pm.rescan_plugin(NAME)
    host._pm_for_deferred = pm
    registry = ContextPolicyRegistry()
    components = ("context_tiers", "budget_resolvers")
    loaders = {key: runtime.RuntimeComponentLoader(key, registry) for key in components}
    monkeypatch.setattr(runtime, "_LOADER_SPECS", {key: runtime._LOADER_SPECS[key] for key in components})
    monkeypatch.setattr(runtime, "_persistent_loader", loaders.__getitem__)
    monkeypatch.setattr(runtime, "_warmup_component_stamps", {})
    monkeypatch.setattr(runtime, "_warmup_component_done", {})
    calls = []

    def scan():
        calls.append(True)
        loaders["context_tiers"]._occupied_by_source[f"plugin:{NAME}"] = {"test"}
        return {NAME}

    monkeypatch.setattr(loaders["context_tiers"], "scan_roots", scan)
    monkeypatch.setattr(loaders["budget_resolvers"], "scan_roots", lambda: set())
    assert runtime.warmup_component("context_tiers") == {NAME}
    assert runtime.warmup_component("budget_resolvers") == set()
    host._deferred_warmup_runtime_components()
    assert pm.runtime_snapshot(NAME)["components"] == {"context_tiers": "active", "budget_resolvers": "unknown"}
    assert calls == [True]


def test_startup_observes_registrations_without_guessing_from_manifest(plugin_reload_host, monkeypatch):
    from plugins.extension_host import dependencies
    from plugins.extension_host.loaders import runtime_component_loader

    pm, host = plugin_reload_host
    root = install(pm, "skills").parent.parent
    for folder in ("tools", "providers", "model_adapters"):
        (root / folder).mkdir()
        write(root / folder / "entry.py", "def register(registry): pass")
    pm.rescan_plugin(NAME)
    host._pm_for_deferred = pm
    watcher = SimpleNamespace(scan_now=lambda **kw: None, _loaded={NAME: {"test"}})
    providers = SimpleNamespace(ensure_loaded=lambda: None, provider_sources=lambda: [f"plugin:{NAME}"])
    monkeypatch.setattr(dependencies, "plugin_tool_loader", SimpleNamespace(ensure_plugin_tool_watcher=lambda: watcher))
    monkeypatch.setattr(dependencies, "provider_loader", SimpleNamespace(ensure_provider_watcher=lambda: watcher))
    provider_type = SimpleNamespace(get_instance=lambda: providers)
    monkeypatch.setattr(dependencies, "provider_registry", SimpleNamespace(ProviderRegistry=provider_type))
    monkeypatch.setattr(runtime_component_loader, "warmup_runtime_components", lambda: {"model_adapters": {NAME}})
    host._deferred_rescan_plugin_tools()
    host._deferred_warmup_providers()
    host._deferred_warmup_runtime_components()
    snap = pm.runtime_snapshot(NAME)
    assert snap["state"] == "partial"
    assert snap["components"] == {
        "tools": "active",
        "providers": "active",
        "model_adapters": "active",
        "skills": "unknown",
    }
    get_reloader_registry().register("tools", lambda ctx: False)
    monkeypatch.setattr(host, "_component_registered", lambda *a: False)
    host._reload_single_plugin(NAME, "tools")
    host._deferred_rescan_plugin_tools()
    assert pm.runtime_snapshot(NAME)["components"]["tools"] == "failed"


def test_retry_cleanup_disabled_does_not_start_components(plugin_reload_host, monkeypatch):
    pm, host = plugin_reload_host
    install(pm, "skills")
    calls = []
    pm.get_plugin(NAME).disabled_by_user = True
    monkeypatch.setattr(pm, "is_enabled", lambda n: False)
    monkeypatch.setattr(host, "emit_plugin_changed", lambda *a, **k: None)
    reg = get_reloader_registry()
    reg.register("skills", lambda ctx: calls.append(ctx.plugin) or False)
    host._deactivate_instance(pm.get_plugin(NAME))
    assert pm.runtime_snapshot(NAME)["state"] == "cleanup_failed"
    reg.register("skills", lambda ctx: calls.append(ctx.plugin) or True)
    host.retry_plugin(NAME)
    assert calls == [None, None]
    assert pm.runtime_snapshot(NAME)["state"] == "stopped"


def test_late_unload_cannot_remove_reenabled_plugin(plugin_reload_host, monkeypatch):
    import threading

    from plugins.extension_host import host as host_mod

    pm, host = plugin_reload_host
    install(pm, "skills")
    callbacks, calls = [], []
    monkeypatch.setattr(host_mod.PluginHostService, "_instance", host)
    monkeypatch.setattr(host_mod, "run_on_main_thread", lambda fn: callbacks.append(fn) or True)
    get_reloader_registry().register("skills", lambda ctx: calls.append(ctx.plugin is not None) or True)
    pm.get_plugin(NAME).disabled_by_user = True
    worker = threading.Thread(target=pm._unload_plugin_components, args=(NAME,))
    worker.start()
    worker.join(5)
    assert len(callbacks) == 1
    pm.get_plugin(NAME).disabled_by_user = False
    host._reload_single_plugin(NAME, "skills")
    callbacks[0]()
    assert calls == [True] and pm.runtime_snapshot(NAME)["state"] == "active"


def test_reentrant_disable_stops_remaining_components(plugin_reload_host):
    pm, host = plugin_reload_host
    install(pm, "commands", "skills")
    calls = []

    def disable(ctx):
        ctx.plugin.disabled_by_user = True
        return True

    reg = get_reloader_registry()
    reg.register("commands", disable)
    reg.register("skills", lambda ctx: calls.append(ctx.plugin) or True)
    host._reload_single_plugin(NAME, "__manifest__")
    assert not calls
    assert pm.runtime_snapshot(NAME)["state"] == "stopped"


def test_before_deferred_registration_first_manual_load_still_works(plugin_reload_host, monkeypatch):
    from drifox_zero import kernel

    pm, host = plugin_reload_host
    install(pm, "skills")
    host._agent_manager = None
    registry = kernel.ComponentReloaderRegistry()
    monkeypatch.setattr(kernel, "_registry", registry)
    assert host._reload_single_plugin(NAME, "skills")["skills"]
    assert pm.runtime_snapshot(NAME)["state"] == "active"


def test_configuration_only_toggle_waits_for_real_completion(plugin_reload_host, monkeypatch):
    pm, host = plugin_reload_host
    install(pm, "skills")
    enabled, disabled = {NAME}, set()
    monkeypatch.setattr(pm, "_get_enabled_set", enabled.copy)
    monkeypatch.setattr(pm, "_get_disabled_set", disabled.copy)
    monkeypatch.setattr(pm, "_save_enabled_set", lambda names: enabled.clear() or enabled.update(names))
    monkeypatch.setattr(pm, "_save_disabled_set", lambda names: disabled.clear() or disabled.update(names))
    monkeypatch.setattr(pm, "is_enabled", enabled.__contains__)
    get_reloader_registry().register("skills", lambda ctx: True)
    host._reload_single_plugin(NAME, "skills")
    pm.disable_plugin(NAME, load_components=False)
    snap = pm.runtime_snapshot(NAME)
    assert not snap["enabled"] and snap["state"] == "stopping"
    host._deactivate_instance(pm.get_plugin(NAME))
    assert pm.runtime_snapshot(NAME)["state"] == "stopped"
    pm.enable_plugin(NAME, load_components=False)
    snap = pm.runtime_snapshot(NAME)
    assert snap["enabled"] and snap["state"] == "loading"
    host._reload_single_plugin(NAME, "__manifest__")
    assert pm.runtime_snapshot(NAME)["state"] == "active"


def test_source_switch_does_not_inherit_previous_receipt(plugin_reload_host, monkeypatch):
    pm, host = plugin_reload_host
    install(pm, "skills")
    get_reloader_registry().register("skills", lambda ctx: False)
    host._reload_single_plugin(NAME, "skills")
    assert pm.runtime_snapshot(NAME)["state"] == "failed"
    root = pm._app_data_dir / "plugins" / NAME
    (root / ".drifox-plugin").mkdir(parents=True)
    write(root / ".drifox-plugin/plugin.json", json.dumps({"name": NAME}))
    (root / "skills").mkdir()
    monkeypatch.setattr(pm, "_allow_user_override", lambda: True)
    assert pm.rescan_plugin(NAME)
    assert pm.get_plugin(NAME).path == root
    assert pm.runtime_snapshot(NAME)["state"] == "discovered"


def test_batch_runtime_snapshots_are_current_and_read_settings_once(tmp_path, monkeypatch):
    from plugins.extension_host.managers.plugin_manager import PluginInfo, PluginManager

    pm = PluginManager.__new__(PluginManager)
    pm._plugins = {
        name: PluginInfo(name, {"components": {"ui": True, "tools": True}}, tmp_path / name)
        for name in ("active", "disabled", "hidden", "blocked")
    }
    plugins = pm.list_plugins()
    plugins[0].runtime.observe("ui")
    plugins[2].disabled_by_user = True
    plugins[3].plugin_deps_reason = "依赖不可用"
    enabled = {"active", "hidden", "blocked"}
    disabled = {"active:tools"}
    reads = []
    monkeypatch.setattr(pm, "_get_enabled_set", lambda: reads.append("enabled") or enabled.copy())
    monkeypatch.setattr(pm, "disabled_keys", lambda: reads.append("disabled") or frozenset(disabled))

    for _ in range(2):
        reads.clear()
        group = pm.runtime_snapshots(plugins)
        assert reads == ["enabled", "disabled"]
        assert group == {p.name: pm.runtime_snapshot(p.name) for p in plugins}
        assert not group["hidden"]["enabled"] and group["blocked"]["state"] == "blocked"
        group["active"]["components"].clear()
        enabled.add("disabled")
        disabled.clear()



def test_reload_receipts_track_attempts_and_safe_diagnostic(plugin_reload_host, monkeypatch):
    pm, host = plugin_reload_host
    manifest = install(pm, "skills")
    root = manifest.parent.parent
    path = root / "skills/example.py"
    reg = get_reloader_registry()
    reg.register("skills", lambda ctx: True)
    host._reload_single_plugin(NAME, "skills")
    first = pm.runtime_snapshot(NAME)["receipts"]["skills"]
    assert first["stage"] == "dispatch" and first["state"] == "active"
    assert first["attempt"] == first["active_attempt"] and first["elapsed_ms"] >= 0

    def fault(ctx):
        compile("broken =", str(path), "exec")

    reg.register("skills", fault)
    monkeypatch.setattr(host, "_component_registered", lambda name, component: True)
    host._reload_single_plugin(NAME, "skills")
    failed = pm.runtime_snapshot(NAME)["receipts"]["skills"]
    assert failed["attempt"] > first["attempt"]
    assert failed["active_attempt"] == first["active_attempt"] and failed["state"] == "retained"
    assert failed["reason"] == "syntax" and failed["error_type"] == "SyntaxError"
    assert failed["file"] == "skills/example.py" and failed["line"] == 1

    # Returned snapshots can be edited by a consumer without changing the stored receipt.
    failed["file"] = "mutated"
    assert pm.runtime_snapshot(NAME)["receipts"]["skills"]["file"] == "skills/example.py"
    reg.register("skills", lambda ctx: True)
    host._reload_single_plugin(NAME, "skills")
    fixed = pm.runtime_snapshot(NAME)["receipts"]["skills"]
    assert fixed["state"] == "active" and fixed["attempt"] == fixed["active_attempt"] > first["attempt"]
    assert "file" not in fixed and "reason" not in fixed


def test_reload_receipts_ignore_superseded_generation(plugin_reload_host):
    pm, host = plugin_reload_host
    install(pm, "skills")
    reg = get_reloader_registry()

    def outer(ctx):
        running = pm.runtime_snapshot(NAME)["receipts"]["skills"]
        assert running["state"] == "loading"
        reg.register("skills", lambda inner: True)
        host._reload_single_plugin(NAME, "skills")
        return False

    reg.register("skills", outer)
    host._reload_single_plugin(NAME, "skills")
    current = pm.runtime_snapshot(NAME)["receipts"]["skills"]
    assert current["state"] == "active" and current["attempt"] == current["active_attempt"]
    assert current["attempt"] > 1 and "reason" not in current
