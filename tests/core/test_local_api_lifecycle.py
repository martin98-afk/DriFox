"""本地 API 设置开关应释放端口，连续改选只留下最后一次请求的服务。"""

import http.client
import json
import socket
import time

import pytest

from plugins.integrations.local_service import api_server


def _wait_healthy(service, port):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=0.25)
        try:
            conn.request("GET", "/health")
            if json.load(conn.getresponse())["running"] and service.server is not None and service.server.started:
                return
        except OSError, http.client.HTTPException:
            pass
        finally:
            conn.close()
        time.sleep(0.02)
    raise AssertionError("重启后未收到新服务的健康响应")


def _current_run(service):
    done = service._last_run
    assert done is not None
    return done


def test_stop_and_immediate_restart_releases_listener(unused_tcp_port):
    port = unused_tcp_port
    service = previous = api_server.start_llm_api_service(host="127.0.0.1", port=port)
    try:
        _wait_healthy(previous, port)
        assert previous.server is not None and previous.server.config.ws_protocol_class is None
        for _ in range(3):
            api_server.stop_llm_api_service()
            service = api_server.start_llm_api_service(host="127.0.0.1", port=port)
        _wait_healthy(service, port)
        assert _current_run(previous).is_set()
    finally:
        api_server.stop_llm_api_service()
    assert _current_run(service).wait(5)
    assert not api_server.is_service_running()
    with socket.socket() as sock:
        assert sock.connect_ex(("127.0.0.1", port)) != 0


def test_repeated_start_switches_the_actual_listener_and_keeps_same_endpoint(unused_tcp_port_factory):
    first, second = unused_tcp_port_factory(), unused_tcp_port_factory()

    def start(port):
        return api_server.start_llm_api_service(host="127.0.0.1", port=port)

    service = start(first)
    try:
        _wait_healthy(service, first)
        previous = _current_run(service)
        assert start(first)._last_run is previous
        service = start(second)
        assert service._last_run is not previous
        _wait_healthy(service, second)
        assert previous.is_set()
        assert service.server is not None and service.server.config.port == second
        with socket.socket() as sock:
            assert sock.connect_ex(("127.0.0.1", first)) != 0
    finally:
        api_server.stop_llm_api_service()
        assert _current_run(service).wait(5)


def test_http_extension_routes_keep_protocol_selection(monkeypatch, unused_tcp_port):
    import uvicorn

    service = api_server.LLMAPIService(host="127.0.0.1", port=unused_tcp_port)
    options = []

    @service.app.websocket("/extension")
    async def extension():
        pass

    async def serve(server):
        options.append(server.config.ws)

    monkeypatch.setattr(uvicorn.Server, "serve", serve)
    service.start(background=False)
    assert options == ["auto"]


@pytest.mark.parametrize("finish", ["start", "stop", "replace"])
def test_docs_wait_for_this_server_run_without_blocking(monkeypatch, unused_tcp_port, finish):
    import asyncio
    import threading
    import webbrowser

    import uvicorn

    started = threading.Event()
    proceed = threading.Event()
    opened = threading.Event()
    calls = []

    async def serve(server):
        started.set()
        while not server.should_exit:
            if proceed.is_set():
                server.started = True
            await asyncio.sleep(0.01)

    def visit(url):
        calls.append(url)
        opened.set()

    monkeypatch.setattr(uvicorn.Server, "serve", serve)
    monkeypatch.setattr(webbrowser, "open", visit)
    service = api_server.start_llm_api_service(host="127.0.0.1", port=unused_tcp_port)
    try:
        assert started.wait(3)
        api_server.open_docs()
        api_server.open_docs()
        assert not opened.is_set()
        if finish != "start":
            previous = _current_run(service)
            service.stop()
            assert previous.wait(2)
            if finish == "replace":
                service.start()
        proceed.set()
        if finish == "start":
            assert opened.wait(2)
            assert calls == [f"http://localhost:{unused_tcp_port}/docs"]
        else:
            assert not opened.wait(0.15)
    finally:
        proceed.set()
        api_server.stop_llm_api_service()
        assert _current_run(service).wait(3)
