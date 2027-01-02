"""Use the real settings protocol with isolated in-memory sources and synthetic clients."""

from types import SimpleNamespace
from unittest.mock import Mock
from weakref import proxy

from plugins.tool_backend.services.mcp_settings import ConnectionSettings


def bind_connections(bridge, clients=None, update=None):
    bridge = proxy(bridge)
    if clients is None:
        clients = Mock()
        clients.get_status.return_value = []
    sources = SimpleNamespace(
        is_initialized=lambda: True,
        get_mcp_servers=lambda: bridge._get_servers(),
        update_mcp_server=update,
    )
    domain = ConnectionSettings(lambda: clients, lambda: bridge.cfg, lambda: sources)
    bridge._connections = lambda: domain
    return clients
