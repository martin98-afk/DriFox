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
