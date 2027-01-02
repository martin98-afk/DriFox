"""Synthetic MCP client and LSP installation plans. No terminal or transport used."""

from types import SimpleNamespace
from unittest.mock import Mock

from plugins.tool_backend.services.mcp_settings import ConnectionSettings


def test_mcp_mode_failure_cannot_start_or_disconnect():
    source = Mock()
    source.get_mcp_servers.return_value = [{"name": "local", "_source": "fixture", "command": "synthetic"}]
    source.update_mcp_server.return_value = False
    clients = Mock()
    domain = ConnectionSettings(clients, Mock(), lambda: source)
    assert domain.set_modes({"local": "always", "unknown": "off"}, Mock()) == ["local", "unknown"]
    source.update_mcp_server.assert_called_once_with(
        "local", {"_source": "fixture", "enabled": True, "onDemand": False}
    )
    clients.assert_not_called()


def test_status_does_not_expose_client_or_config():
    client = Mock()
    client.get_status.return_value = [{"name": "local", "connected": True, "tools": ["probe"], "error": "private"}]
    settings = SimpleNamespace(mcp_enabled=SimpleNamespace(value=False))
    domain = ConnectionSettings(lambda: client, lambda: settings)
    assert domain.statuses() == {"local": {"connected": True, "state": None, "ephemeral": False, "tools": []}}
    assert not domain.refresh_authorization("local", Mock())
    client.connect_server_background.assert_not_called()


def test_lsp_command_uses_current_registration_and_never_launches(monkeypatch):
    from plugins.tool_backend.lsp.lsp_manager import LspManager

    manager = LspManager.__new__(LspManager)
    manager._stopping = False
    client = Mock(is_running=False, config=SimpleNamespace(install_hint="pip install local-fixture"))
    client.is_command_available.return_value = False
    manager._clients = {"local": client}
    monkeypatch.setattr("shutil.which", lambda cmd: "/virtual/uv")
    assert manager.installation_command("local") == "uv pip install local-fixture"
    client.is_running = True
    assert not manager.installation_command("local")
    assert not manager.installation_command("unknown")
    client.start.assert_not_called()
