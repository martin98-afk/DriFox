"""依赖绑定、权限变化和真实前端网关的资源释放。"""

import secrets
import socket
import threading
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from drifox_zero.capabilities.registry import CapabilityRegistry
from drifox_zero.testing import PluginTestRuntime


def test_bindings_release_their_own_resources():
    registry = CapabilityRegistry()
    registry.register("session.read", lambda _: 1)
    pool = registry.build_pool(plugin="probe", host=None, surface="ui", declared={"session.read"})
    owner = pool.enter_context(BytesIO())
    readers = []

    def setup(ready):
        readers.append(ready.enter_context(BytesIO()))
        if ready["session.read"] == 2:
            raise RuntimeError("未通过新版本检查")

    pool.inject("session.read", setup)
    assert not readers[0].closed
    registry.register("session.read", lambda _: 2)
    assert len(readers) == 2 and all(r.closed for r in readers)
    registry.register("session.read", lambda _: 3)
    assert not readers[-1].closed
    registry.unregister("session.read")
    assert readers[-1].closed and not owner.closed
    registry.release_plugin("probe")
    assert owner.closed


def test_gateway_closes_listener_on_reload():
    plugin = Path(__file__).resolve().parents[2] / "plugins/frontend-gateway"
    required = ["session.command", "session.state", "session.events"]
    with PluginTestRuntime(plugin, values=dict.fromkeys(required, lambda: None)) as runtime:
        stop = threading.Event()
        bridge = runtime["frontend-gateway:serve"](
            port=0, stdio=False, output=None, stopped=stop, token=secrets.token_urlsafe(32)
        )
        url = urlsplit(bridge["address"]["url"])
        assert url.hostname == "127.0.0.1" and url.port is not None
        address = (url.hostname, url.port)
        with socket.create_connection(address, timeout=1):
            assert not stop.is_set()
        runtime.reload()
        assert stop.wait(1)
        with pytest.raises(ConnectionRefusedError):
            socket.create_connection(address, timeout=1)
        bridge["close"]()
