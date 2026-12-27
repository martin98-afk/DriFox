"""真实 HTTP/1.1 字节流。复用同一客户端并不保证复用 TCP 连接。"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module

import pytest

from plugins.foundation.utils.model_http import build_model_http_client

transport = import_module("plugins.system-transports.transports.anthropic_messages").AnthropicMessagesTransport()


@pytest.mark.parametrize("framing", ["length", "chunked", "stall"])
def test_worker_stream_observes_end_of_message(monkeypatch, framing):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    ports = []
    release = threading.Event()
    stalled = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            ports.append(self.client_address[1])
            records = [
                {"type": "message_start", "message": {"usage": {"input_tokens": 15, "cache_read_input_tokens": 10}}},
                {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "OK"}},
                {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 3}},
                {"type": "message_stop"},
            ]
            raw = "".join(f"data: {json.dumps(record)}\n\n" for record in records).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            if framing == "length":
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            else:
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                self.wfile.write(b"%x\r\n" % len(raw) + raw + b"\r\n")
                if framing == "stall":
                    if not release.wait(1.5):
                        stalled.set()
                    self.close_connection = True
                    return
                self.wfile.write(b"0\r\n\r\n")

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server, build_model_http_client() as client:
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        cfg = {"模型名称": "local", "API_URL": f"http://127.0.0.1:{server.server_port}"}
        usage = []
        try:
            for _ in range(1 if framing == "stall" else 2):
                stream = transport.create_stream(cfg, [{"role": "user", "content": "test"}], client=client)
                events = list(stream)
                assert events[-1].finish_reason == "stop" and events[0].text == "OK"
                usage.append(next(event.usage for event in events if event.type == "usage"))
                assert not client.is_closed
        finally:
            release.set()
            server.shutdown()
            thread.join()
    assert not stalled.is_set()
    assert len(set(ports)) == 1
    assert all(v["prompt_tokens"] == 25 and v["completion_tokens"] == 3 for v in usage)
