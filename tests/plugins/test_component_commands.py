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
