"""真实清单与注册表的跨插件热重载，覆盖失效、恢复和重入。"""

import json
import time

from app.plugins import kernel
from tools.eol_guard import write_text_keep_eol as write


def _install(pm, name, **options):
    root = pm._SYSTEM_PLUGIN_DIR / name
    manifest = root / ".drifox-plugin" / "plugin.json"
    manifest.parent.mkdir(parents=True)
    (root / "skills").mkdir()
    write(manifest, json.dumps({"name": name, "version": "1.0.0", **options}))
    pm.rescan_plugin(name)
    return manifest


def _chain(pm, svc, monkeypatch):
    manifest = _install(pm, "base")
    _install(pm, "middle", dependencies={"plugins": {"base": ">=1.0.0"}})
    _install(pm, "leaf", dependencies={"plugins": {"middle": "*"}})
    _install(pm, "other")
    actions = []
    kernel.get_reloader_registry().register(
        "skills", lambda ctx: actions.append((ctx.plugin_name, ctx.plugin is not None)) or True
    )
    monkeypatch.setattr(svc, "emit_plugin_changed", lambda result, name: None)
    monkeypatch.setattr(svc, "_release_plugin_host_resources", lambda name: None)
    monkeypatch.setattr(pm, "_unload_plugin_ui", lambda name: None)
    return manifest, actions


def test_removing_and_restoring_dependency_only_restarts_affected_plugins(plugin_reload_host, monkeypatch, qtbot):
    pm, svc = plugin_reload_host
    manifest, actions = _chain(pm, svc, monkeypatch)
    manifest.unlink()
    svc._reload_single_plugin("base", "__manifest__")
    assert actions == [("leaf", False), ("middle", False), ("base", False)]
    assert pm.get_plugin("leaf").load_blocked
    write(manifest, '{"name":"base", "version":"2.0.0"}')
    svc._reload_single_plugin("base", "__manifest__")
    qtbot.waitUntil(lambda: len(actions) >= 6)
    assert actions[3:] == [("base", True), ("middle", True), ("leaf", True)]
    assert not pm.get_plugin("leaf").load_blocked


def test_live_plugin_becomes_incompatible(plugin_reload_host, monkeypatch):
    pm, svc = plugin_reload_host
    manifest, actions = _chain(pm, svc, monkeypatch)
    write(manifest, '{"name":"base","min_host_version":"9999.0.0"}')
    svc._reload_single_plugin("base", "__manifest__")
    assert actions == [("leaf", False), ("middle", False), ("base", False)]
    svc._reload_single_plugin("base", "skills")
    assert len(actions) == 3


def test_one_scan_for_two_components_and_failed_plugin_yields(plugin_reload_host, monkeypatch):
    pm, svc = plugin_reload_host
    manifest = _install(pm, "demo")
    (manifest.parent.parent / "commands").mkdir()
    scans, calls, sent, timers = [], [], [], []
    original = pm.rescan_plugin
    monkeypatch.setattr(pm, "rescan_plugin", lambda name: scans.append(name) or original(name))
    for component in ("commands", "skills"):
        kernel.get_reloader_registry().register(component, lambda ctx: calls.append(ctx.component) or True)
    svc.emit_plugin_changed = lambda result, name: sent.append((name, result))
    svc._pending_reload_targets = {("demo", "commands"), ("demo", "skills")}
    svc._do_debounced_reload()
    assert scans == ["demo"] and calls == ["commands", "skills"]
    assert len(sent) == 1 and sent[0][0] == "demo" and sent[0][1]["commands"] and sent[0][1]["skills"]
    monkeypatch.setattr("app.core.services.plugin_host_service.QTimer.singleShot", lambda ms, fn: timers.append(fn))

    def load(name, comp):
        if name == "a":
            time.sleep(0.012)
            raise RuntimeError("single plugin failed")
        return {"skills": True}

    svc._do_single_reload = load
    svc._pending_reload_targets = {("a", "skills"), ("b", "skills")}
    svc._do_debounced_reload()
    assert len(sent) == 1 and len(timers) == 1
    timers.pop()()
    assert sent[-1] == ("b", {"skills": True})


def test_full_scan_removes_and_recovers_dependents_in_order(plugin_reload_host, monkeypatch):
    pm, svc = plugin_reload_host
    manifest, actions = _chain(pm, svc, monkeypatch)
    monkeypatch.setattr(pm, "_load_plugin_ui", lambda name: None)
    monkeypatch.setattr(pm, "_get_enabled_set", lambda: set(pm._plugins))
    monkeypatch.setattr(pm, "_plugins_dir_signature", lambda **kw: object())
    svc._agent_manager = None
    monkeypatch.setattr(pm, "_save_discovery_cache", lambda: None)
    manifest.unlink()
    svc.reload_plugin_subsystems()
    assert actions == [("leaf", False), ("middle", False), ("base", False)]
    assert {p.name for p in pm._iter_enabled_plugins("hooks")} == {"other"}
    write(manifest, '{"name":"base","version":"2.0.0"}')
    svc.reload_plugin_subsystems()
    assert actions[3:] == [("base", True), ("middle", True), ("leaf", True)]


def test_restoring_dependency_while_dependents_are_already_queued(plugin_reload_host, monkeypatch):
    pm, svc = plugin_reload_host
    manifest, actions = _chain(pm, svc, monkeypatch)
    manifest.unlink()
    svc._reload_single_plugin("base", "__manifest__")
    write(manifest, '{"name":"base","version":"2.0.0"}')
    svc._RELOAD_BUDGET_MS = 1000
    svc._pending_reload_targets = {("base", "__manifest__"), ("leaf", "skills"), ("middle", "skills")}
    timers = []
    monkeypatch.setattr("app.core.services.plugin_host_service.QTimer.singleShot", lambda ms, fn: timers.append(fn))
    svc._do_debounced_reload()
    assert actions[3:] == [("base", True), ("middle", True), ("leaf", True)]
    assert not svc._pending_reload_targets and not timers


def test_ui_discovery_applies_gates_and_only_registers_once(plugin_reload_host, monkeypatch):
    from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

    pm, svc = plugin_reload_host
    svc._agent_manager = None
    monkeypatch.setattr(pm, "_save_discovery_cache", lambda: None)
    monkeypatch.setattr(pm, "_get_disabled_set", lambda: {"disabled"})
    monkeypatch.setattr(pm, "is_component_enabled", lambda *a: True)
    calls = []
    reg = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "_instance", reg)
    monkeypatch.setattr(reg, "ensure_plugin_loaded", lambda name, path: calls.append(name) or True)
    monkeypatch.setattr(reg, "reload_plugin", lambda name, path: calls.append(name) or True)
    for name in ("active", "disabled", "incompatible"):
        root = pm._SYSTEM_PLUGIN_DIR / name
        manifest = root / ".drifox-plugin" / "plugin.json"
        manifest.parent.mkdir(parents=True)
        (root / "ui").mkdir()
        write(root / "ui" / "__init__.py", "def register_ui(reg): pass")
        write(
            manifest, json.dumps({"name": name, "min_host_version": "9999.0.0" if name == "incompatible" else "0.0.1"})
        )
    svc.reload_plugin_subsystems()
    assert calls == ["active"]
    pm._load_plugin_ui("incompatible")
    pm._load_plugin_ui("disabled")
    assert calls == ["active"]


def test_full_scan_does_not_remove_or_cache_a_half_written_manifest(plugin_reload_host, monkeypatch):
    pm, svc = plugin_reload_host
    manifest, actions = _chain(pm, svc, monkeypatch)
    svc._agent_manager = None
    write(manifest, '{"name":"base",')
    svc.reload_plugin_subsystems()
    assert actions == []
    assert pm.get_plugin("base").version == "1.0.0"
    assert not pm.get_plugin("leaf").load_blocked
    assert not pm._discovery_cache_path().exists()
    write(manifest, '{"name":"base","version":"2.0.0"}')
    svc.reload_plugin_subsystems()
    assert pm.get_plugin("base").version == "2.0.0"
    assert actions == [("base", True)]


def test_component_only_edits_skip_graph_evaluation_but_recheck_external_disable(plugin_reload_host, monkeypatch):
    from app.plugins import plugin_deps

    pm, svc = plugin_reload_host
    disabled = set()
    monkeypatch.setattr(pm, "_get_disabled_set", disabled.copy)
    manifest, actions = _chain(pm, svc, monkeypatch)
    evaluations = []
    evaluate = plugin_deps.evaluate

    def track(*args, **kwargs):
        evaluations.append(1)
        return evaluate(*args, **kwargs)

    monkeypatch.setattr(plugin_deps, "evaluate", track)
    svc._reload_single_plugin("base", "skills")
    svc._reload_single_plugin("middle", "skills")
    assert evaluations == []
    disabled.add("base")
    svc._reload_single_plugin("base", "skills")
    assert evaluations == [1]
    # 外部停用也要在依赖方之后撤销 base 本身的注册。
    assert actions == [("base", True), ("middle", True), ("leaf", False), ("middle", False), ("base", False)]
    assert pm.get_plugin("base").disabled_by_user
    write(manifest, '{"name":"base","version":"2.0.0"}')
    svc._reload_single_plugin("base", "__manifest__")
    assert evaluations == [1, 1]
