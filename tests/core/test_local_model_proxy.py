"""本机模型发现和对话不应绕到系统代理。"""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest


@pytest.fixture
def local_model(monkeypatch):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            data = json.dumps({"object": "list", "data": [{"id": "local-demo", "object": "model"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(data)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        for key in ("no_proxy", "NO_PROXY"):
            monkeypatch.delenv(key, raising=False)
        monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1"
        finally:
            server.shutdown()
            thread.join(timeout=3)


def test_discovery_uses_local_server(local_model):
    from plugins.conversation_engine.core.modelmeta.provider_models import fetch_provider_models

    assert fetch_provider_models(local_model, "", "local", "none") == (["local-demo"], [], "ok")


def test_native_transport_uses_local_server(local_model):
    from plugins.foundation.utils.model_http import build_model_http_client

    with build_model_http_client() as client:
        assert client.get(local_model + "/models").status_code == 200


@pytest.mark.parametrize("key", ["", "local-test"])
def test_openai_transport_uses_local_server(local_model, key):
    from plugins.foundation.utils.http_client import build_openai_client

    with build_openai_client(key, local_model, timeout=2) as client:
        assert client.models.list().data[0].id == "local-demo"


def test_invalid_local_url_is_reported_as_unreachable():
    from plugins.conversation_engine.core.modelmeta.provider_models import fetch_provider_models

    assert fetch_provider_models("http://[::1", "", "local", "none") == ([], [], "unreachable")


def test_discovery_preserves_proxy_defaults_for_remote_host(monkeypatch):
    from unittest.mock import Mock

    from plugins.conversation_engine.core.modelmeta import provider_models

    request = Mock(return_value=Mock(status_code=200, json=lambda: ["demo"]))
    monkeypatch.setattr(provider_models.requests, "get", request)
    assert provider_models.fetch_provider_models("https://localhost.example/v1", "", "demo") == (["demo"], [], "ok")
    assert "proxies" not in request.call_args.kwargs
