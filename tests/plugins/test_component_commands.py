from types import SimpleNamespace

import pytest

from plugins.extension_host.services import desktop_plugins as host


def test_switch_commits_before_reload_and_drops_stale_commands(monkeypatch):
    state = {"enabled": True}
    reloads, queued = [], []
    monkeypatch.setattr(host, "_manager", lambda: SimpleNamespace(
        is_component_enabled=lambda *_: state["enabled"],
        set_component_enabled=lambda name, key, value: state.update(enabled=value),
    ))
    monkeypatch.setattr(host, "on_plugin_component_toggled", lambda *args: reloads.append(args))
    monkeypatch.setattr(host, "invalidate_item_index", lambda: None)
    options = dict(components=("tools",), defer=lambda fn, receipt: queued.append(fn))
    for invalid in ("comp:demo:ui", "comp:demo:agents", "item:demo:tools:", "comp:demo:tools:more"):
        with pytest.raises(ValueError):
            host.submit_switch(invalid, False, **options)
    assert not queued
    assert host.submit_switch("comp:demo:tools", False, **options)["rebuild"]
    assert not state["enabled"] and not reloads
    assert not host.submit_switch("comp:demo:tools", False, **options)
    host.submit_switch("comp:demo:tools", True, **options)
    for fn in queued:
        fn()
        fn()
    assert reloads == [("demo", "tools", True)]


def test_missing_context_distinguishes_alias_and_disabled_conflict(monkeypatch):
    from plugins.extension_host.component_items import ComponentItem

    plugin = SimpleNamespace(name="sample", has_component=lambda _: True, load_blocked=False)
    monkeypatch.setattr(host, "list_plugins", lambda: [plugin])
    monkeypatch.setattr(host, "disabled_items", lambda *_: ["blocked"])
    monkeypatch.setattr(host, "is_enabled", lambda *_: True)
    monkeypatch.setattr(host, "is_component_enabled", lambda *_: True)
    monkeypatch.setattr(host, "declared_context_items", lambda *_: [
        ComponentItem("alias", "展示名称"), ComponentItem("blocked", "冲突"),
    ])
    rows = host.missing_context_modules(
        {"real": "plugin:sample", "blocked": "plugin:other"}, {"real": "展示名称"}, {"other": "其他插件"}
    )
    assert [r["id"] for r in rows] == ["blocked"]
    assert "已停用" in rows[0]["status"] and "其他插件" in rows[0]["status"]


def test_desktop_v1_invalidations_are_scoped_and_detached(monkeypatch):
    from plugins.extension_host.host import PluginHostService
    from plugins.extension_host.services import desktop_runtime

    service = PluginHostService.__new__(PluginHostService)
    monkeypatch.setattr(service, "_replay_pending_config_cards", lambda: None)
    monkeypatch.setattr(service, "_trigger_plugin_changed_hook", lambda *args: None)
    monkeypatch.setattr(desktop_runtime, "_host_service", lambda: service)
    events = []
    first = desktop_runtime.subscribe_changes_v1(events.append)
    second = desktop_runtime.subscribe_changes_v1(events.append)
    first()
    service.emit_plugin_changed({"agents": 2, "providers": False, "ui": True, "private": object()}, "demo")
    second()
    service.emit_plugin_changed({"ui": True}, "demo")
    assert events == [{"version": 1, "_plugin_name": "demo", "_event_seq": 1,
                       "agents": 2, "providers": False, "ui": True}]


def test_retry_cannot_restart_a_replacement(monkeypatch):
    from plugins.extension_host.services import settings_ui

    original = SimpleNamespace()
    replacement = SimpleNamespace()
    manager = SimpleNamespace(get_plugin=lambda name: replacement)
    monkeypatch.setattr(settings_ui, "_manager", lambda: manager)
    monkeypatch.setattr(host, "retry_plugin", lambda name: pytest.fail("stale retry"))
    result = settings_ui.retry_failed_v1("demo", settings_ui._generation(original))
    assert result == {"version": 1, "state": "stale"}


def test_switch_v1_consumes_queued_reload_even_when_view_disappears(monkeypatch):
    import json
    from plugins.extension_host import dependencies

    queued, reloads = [], []
    state = {"enabled": False}
    monkeypatch.setattr(dependencies, "dispatch", SimpleNamespace(post=queued.append))
    monkeypatch.setattr(host, "_manager", lambda: SimpleNamespace(
        is_component_enabled=lambda *_: state["enabled"],
        set_component_enabled=lambda name, key, value: state.update(enabled=value),
    ))
    monkeypatch.setattr(host, "on_plugin_component_toggled", lambda *args: reloads.append(args))
    monkeypatch.setattr(host, "invalidate_item_index", lambda: None)
    receipt = host.switch_v1("comp:sample:tools", True, components=["tools"])
    assert json.loads(json.dumps(receipt))["state"] == "queued"
    assert not reloads
    queued[0]()
    queued[0]()
    assert reloads == [("sample", "tools", True)]
