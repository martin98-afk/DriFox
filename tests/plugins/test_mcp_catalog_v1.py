"""MCP settings contract through the Qt settings bridge and the host service."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

from plugins.tool_backend.services import mcp_settings


def domain_for(server):
    clients = Mock()
    clients.get_status.return_value = [
        {
            "name": server["name"],
            "state": "connected",
            "connected": True,
            "ephemeral": True,
            "tools": ["lookup"],
            "error": "secret",
        }
    ]
    source = SimpleNamespace(is_initialized=lambda: True, get_mcp_servers=lambda: [server])
    cfg = SimpleNamespace(mcp_enabled=SimpleNamespace(value=True))
    return mcp_settings.ConnectionSettings(lambda: clients, lambda: cfg, lambda: source), clients, cfg


def test_catalog_and_polling_share_states_without_private_configuration():
    server = {
        "name": "docs",
        "_source": "/secret/demo/.mcp.json",
        "type": "http",
        "url": "https://u:secret@example.com/path?token=secret",
        "headers": {"key": "secret"},
        "args": ["secret"],
        "env": {"TOKEN": "secret"},
        "enabled": False,
        "onDemand": True,
        "credential": {"value": "secret", "label": "Key", "getUrl": "https://keys.example/?token=secret"},
    }
    api, clients, cfg = domain_for(server)
    for enabled, state, tools in [(True, "temporary", ["lookup"]), (False, "global_off", [])]:
        cfg.mcp_enabled.value = enabled
        catalog = api.catalog_v1()
        states = api.states_v1()
        assert "secret" not in json.dumps([catalog, states])
        assert catalog["version"] == states["version"] == 1
        row = catalog["rows"][0]
        assert row["description"] == "example.com" and row["mode"] == "auto"
        assert row["state"] == states["rows"][0]["state"] == state
        assert row["tools"] == states["rows"][0]["tools"] == tools
        assert not row["editable"] and api.editor_v1("docs", server["_source"]) is None
    clients.connect_server_background.assert_not_called()


def test_oauth_confirmation_cannot_retarget_or_reveal_options(monkeypatch):
    server = {
        "name": "docs",
        "_source": "/demo/.mcp.json",
        "auth": {"type": "oauth", "scope": "secret"},
        "url": "https://example.com/secret",
    }
    api, clients, _ = domain_for(server)
    oauth = Mock()
    oauth.owner.return_value = "demo"
    monkeypatch.setattr(mcp_settings, "mcp_authorization", oauth)
    events = []
    revision = api.oauth_target_v1("docs")
    server["url"] += "/changed"
    assert not api.oauth_v1("docs", "revoke_confirmed", revision, events.append)
    clients.disconnect_server_background.assert_not_called()
    oauth.revoke_confirmed.assert_not_called()
    revision = api.oauth_target_v1("docs")
    assert not api.oauth_v1("docs", "revoke", revision, events.append)
    assert api.oauth_v1("docs", "revoke_confirmed", revision, events.append)
    clients.disconnect_server_background.assert_called_once_with("docs")
    oauth.revoke_confirmed.call_args.args[1]("docs", True, "")
    assert events == [
        {
            "version": 1,
            "name": "docs",
            "action": "revoke_confirmed",
            "revision": revision,
            "ok": True,
            "error": "",
            "cancelled": False,
        }
    ]
    assert "secret" not in json.dumps(events)


def test_oauth_row_reports_authorizing(monkeypatch):
    """列表行必须带上「授权等待中」状态，重渲染后按钮才不会退回「授权」。"""
    server = {
        "name": "docs",
        "_source": "/demo/.mcp.json",
        "auth": {"type": "oauth"},
        "url": "https://example.com/mcp",
    }
    api, _clients, _cfg = domain_for(server)
    oauth = Mock()
    oauth.authorized.return_value = False
    oauth.authorizing.return_value = True
    monkeypatch.setattr(mcp_settings, "mcp_authorization", oauth)

    row = api.catalog_v1()["rows"][0]
    assert row["authorized"] is False
    assert row["authorizing"] is True
    assert api.is_authorizing(server) is True

    oauth.authorizing.side_effect = RuntimeError("boom")
    assert api.is_authorizing(server) is False


def test_removal_disconnects_only_after_persistence(monkeypatch):
    api, clients, _ = domain_for({"name": "wiki"})
    sources = Mock()
    monkeypatch.setattr(mcp_settings, "mcp_sources", sources)
    sources.remove_user_server.side_effect = [False, True]
    assert not api.remove_v1("wiki", "source")["removed"]
    clients.disconnect_server_background.assert_not_called()
    assert api.remove_v1("wiki", "source")["removed"]
    clients.disconnect_server_background.assert_called_once_with("wiki")


def test_queued_mode_change_rechecks_source_and_cannot_retarget(monkeypatch):
    from threading import Event

    server = {"name": "a", "_source": "initial"}
    api, clients, _ = domain_for(server)
    entered, release, completed = Event(), Event(), Event()
    events = []

    def store(*args):
        entered.set()
        assert release.wait(5)
        return ""

    sources = Mock()
    sources.save_editor.side_effect = store
    monkeypatch.setattr(mcp_settings, "mcp_sources", sources)
    api._sources().update_mcp_server = Mock()
    try:
        api.submit_editor_v1("a", "initial", {"name": "a"}, events.append)
        assert entered.wait(2)
        api.submit_modes_v1({"a": ["always", "initial"]}, Mock(), lambda e: (events.append(e), completed.set()))
        server["_source"] = "replacement"
    finally:
        release.set()
    assert completed.wait(3)
    assert events == [{"version": 1, "ok": True, "error": ""}, {"version": 1, "failed": ["a"]}]
    api._sources().update_mcp_server.assert_not_called()
    clients.connect_server_background.assert_not_called()


def test_clear_key_checks_source_after_confirmation(monkeypatch, qapp):
    from plugins.qt_frontend.widgets.cards.settings import llm_settings_card as ui
    from plugins.qt_frontend import dependencies

    bridge = ui._McpListBridge.__new__(ui._McpListBridge)
    bridge._server = Mock(side_effect=[{"_source": "old"}, {"_source": "new", "credential": True}])
    card = SimpleNamespace(_mcp_bridge=lambda: bridge, window=lambda: None)
    settings = Mock()
    monkeypatch.setattr(dependencies, "ui_settings", settings)
    monkeypatch.setattr(ui, "_confirm_action", lambda *args: True)
    ui.CapabilityActions._mcp_action_dispatch(card, "mcp:clear_key:docs")
    settings.save_server_key.assert_not_called()
