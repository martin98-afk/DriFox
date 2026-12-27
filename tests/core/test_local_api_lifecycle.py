"""本地 API 设置开关应释放端口，连续改选只留下最后一次请求的服务。"""

import http.client
import json
import socket
import time

from plugins.integrations.local_service import api_server


def test_stop_and_immediate_restart_releases_listener(unused_tcp_port):
    port = unused_tcp_port

    def wait_healthy(service):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=0.25)
            try:
                conn.request("GET", "/health")
                if json.load(conn.getresponse())["running"] and service.server is not None and service.server.started:
                    return
            except (OSError, http.client.HTTPException):
                pass
            finally:
                conn.close()
            time.sleep(0.02)
        raise AssertionError("重启后未收到新服务的健康响应")

    previous = api_server.start_llm_api_service(host="127.0.0.1", port=port)
    try:
        wait_healthy(previous)
        for _ in range(3):
            api_server.stop_llm_api_service()
            service = api_server.start_llm_api_service(host="127.0.0.1", port=port)
        wait_healthy(service)
        assert previous._last_run.is_set()
    finally:
        api_server.stop_llm_api_service()
    assert service._last_run.wait(5)
    assert not api_server.is_service_running()
    with socket.socket() as sock:
        assert sock.connect_ex(("127.0.0.1", port)) != 0
