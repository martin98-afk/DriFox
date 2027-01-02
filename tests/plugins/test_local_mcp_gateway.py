# -*- coding: utf-8 -*-
"""LocalMcpGateway 单测：握手/工具调用/端口/按 plugin 注销。

Run: pytest tests/plugins/test_local_mcp_gateway.py -v
"""
import json
import urllib.request

import pytest


@pytest.fixture
def gateway():
    from plugins.tool_backend.runtime.local_mcp_gateway import LocalMcpGateway

    gw = LocalMcpGateway()
    gw.start()
    yield gw
    gw.stop()


def _post(gw, payload, path="/mcp/browser"):
    req = urllib.request.Request(
        f"http://127.0.0.1:{gw.port}{path}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    # 测试网关只监听回环地址，避免系统代理截走本机握手。
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=5) as r:
        return r.status, json.loads(r.read())


def test_initialize_returns_supported_version(gateway):
    status, body = _post(gateway, {
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                   "clientInfo": {"name": "test", "version": "1"}},
    })
    assert status == 200
    assert body["result"]["protocolVersion"] == "2025-06-18"
    assert "tools" in body["result"]["capabilities"]
    assert body["result"]["serverInfo"]["name"] == "browser"


def test_tools_list_and_call(gateway):
    gateway.register("browser", lambda req: {"text": "PONG"}, plugin="browser",
                     tools=[{"name": "ping", "description": "p",
                             "inputSchema": {"type": "object", "properties": {}}}])
    _, listed = _post(gateway, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert [t["name"] for t in listed["result"]["tools"]] == ["ping"]
    _, called = _post(gateway, {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                "params": {"name": "ping", "arguments": {}}})
    assert called["result"]["content"] == [{"type": "text", "text": "PONG"}]
    assert called["result"]["isError"] is False


def test_unknown_server_returns_jsonrpc_error(gateway):
    status, body = _post(gateway, {"jsonrpc": "2.0", "id": 4, "method": "tools/list"},
                         path="/mcp/nope")
    assert status == 200
    assert body["error"]["code"] == -32602


def test_port_is_dynamic_and_unregister(gateway):
    assert 1024 < gateway.port < 65536
    gateway.register("browser", lambda req: {"text": "x"}, plugin="browser", tools=[])
    gateway.unregister_plugin("browser")
    _, body = _post(gateway, {"jsonrpc": "2.0", "id": 5, "method": "tools/list"},
                    path="/mcp/browser")
    assert "error" in body


def test_unload_hook_calls_unregister(gateway, monkeypatch):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    from plugins.tool_backend.runtime import local_mcp_gateway

    monkeypatch.setattr(local_mcp_gateway, "_gateway", gateway)
    registry = UIPluginRegistry()
    registry.register_input_button("browser", "probe")
    gateway.register("browser", lambda req: {"text": "ok"}, plugin="browser", tools=[])
    gateway.register("other", lambda req: {"text": "ok"}, plugin="other", tools=[])
    request = {"jsonrpc": "2.0", "id": 4, "method": "tools/list"}
    assert "result" in _post(gateway, request)[1]
    assert registry.unload_plugin("browser")
    assert "error" in _post(gateway, request)[1]
    assert "result" in _post(gateway, request, path="/mcp/other")[1]


def test_tools_call_with_image_content_blocks(gateway):
    """handler 返回规范 content 块 → 原样透传，不压成 text。"""
    blocks = [
        {"type": "text", "text": '{"ok":true}'},
        {"type": "image", "data": "aGk=", "mimeType": "image/png"},
    ]
    gateway.register("bili", lambda req: {"content": blocks}, plugin="bili", tools=[])
    _, body = _post(gateway, {"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                              "params": {"name": "bili_cover", "arguments": {}}},
                    path="/mcp/bili")
    assert body["result"]["content"] == blocks
    assert body["result"]["isError"] is False


def test_tools_call_legacy_text_handler_unchanged(gateway):
    gateway.register("bili", lambda req: {"text": "PONG", "isError": True}, plugin="bili", tools=[])
    _, body = _post(gateway, {"jsonrpc": "2.0", "id": 10, "method": "tools/call",
                              "params": {"name": "x", "arguments": {}}},
                    path="/mcp/bili")
    assert body["result"]["content"] == [{"type": "text", "text": "PONG"}]
    assert body["result"]["isError"] is True


def test_registration_skips_reverse_dns_and_retries_thread_failure(monkeypatch):
    import socket
    import threading

    from plugins.tool_backend.runtime import local_mcp_gateway as module

    monkeypatch.setattr(module, "_gateway", None)
    monkeypatch.setattr(socket, "getfqdn", lambda *args: pytest.fail("回环地址无需反向 DNS"))
    assert module.get_gateway(create=False) is None

    def fail_start(self):
        raise RuntimeError("thread unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", fail_start)
        with pytest.raises(RuntimeError, match="thread unavailable"):
            module.get_gateway()
        assert module.get_gateway(create=False) is None
    gateway = module.get_gateway()
    try:
        assert gateway.port and gateway is module.get_gateway(create=False)
        assert _post(gateway, {"jsonrpc": "2.0", "id": 1, "method": "initialize"})[0] == 200
    finally:
        gateway.stop()


def test_simultaneous_first_access_publishes_only_started_gateway(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from plugins.tool_backend.runtime import local_mcp_gateway as module

    entered, release = Event(), Event()
    starts = []

    def start(gateway):
        starts.append(gateway)
        entered.set()
        assert release.wait(5)
        gateway._port = 12345

    monkeypatch.setattr(module, "_gateway", None)
    monkeypatch.setattr(module.LocalMcpGateway, "start", start)
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(module.get_gateway)
        assert entered.wait(5)
        try:
            assert module._gateway is None
            second = executor.submit(module.get_gateway)
        finally:
            release.set()
        assert first.result() is second.result()
        assert starts == [first.result()] and second.result().port == 12345
