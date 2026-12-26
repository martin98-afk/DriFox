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
