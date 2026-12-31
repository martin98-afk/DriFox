"""只使用本地 WebSocket 回环和内存 HTTP 服务，不读取用户凭据。"""

import base64
import gzip
import json
import threading
from compression import zstd
from importlib import import_module

import httpx
import pytest
from websockets.sync.client import connect
from websockets.sync.server import serve

from plugins.foundation.utils.model_http import instrument_client
from plugins.model_backend.contracts.request_control import RequestControl
from plugins.model_backend.inference import response_socket, turn_transport
from plugins.model_backend.inference.model_exchange import ModelExchange
from plugins.model_backend.inference.turn_transport import TurnTransport
from plugins.model_backend.registries.stream_sink_registry import StreamSinkRegistry
from plugins.model_backend.registries.transport_registry import TransportRegistry

CODEX = "https://chatgpt.com/backend-api/codex"
SETTINGS = dict(responses_websocket=True, websocket_hosts="", gzip_hosts="", image_files=False, image_kib=0)
IMAGE = "data:image/png;base64," + base64.b64encode(b"example" * 10000).decode()
USER = {"role": "user", "content": [{"type": "image_url", "image_url": {"url": IMAGE}}]}
CALL = {"type": "function_call", "name": "read", "arguments": '{"path":"x"}', "call_id": "c1"}
REPLY = {"role": "assistant", "tool_calls": [
    {"id": "c1", "type": "function", "function": {"name": "read", "arguments": '{"path": "x"}'}}
]}
TOOL = {"role": "tool", "tool_call_id": "c1", "name": "read", "content": "result"}


@pytest.fixture
def worker(monkeypatch, qapp):
    transports = TransportRegistry()
    sinks = StreamSinkRegistry()
    monkeypatch.setattr(TransportRegistry, "get_instance", staticmethod(lambda: transports))
    monkeypatch.setattr(StreamSinkRegistry, "get_instance", staticmethod(lambda: sinks))
    for name in ("openai_responses", "openai_chat", "anthropic_messages"):
        import_module("plugins.system-transports.transports." + name).register(
            {"model.transport.register": transports.register}
        )
    import_module("plugins.system-stream-sinks.stream_sinks.openai_chat").register({"model.stream.register": sinks.register})
    cfg = {"模型名称": "gpt-6.2-sol", "API_URL": CODEX, "API_KEY": "unused", "协议入口": "transport:openai_responses",
           "context_limit": 65536, "supports_vision": True}
    exchange = ModelExchange(messages=[], session_messages=[], llm_config=cfg)
    exchange._turn_transport = TurnTransport(SETTINGS.copy())
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda *args: pytest.fail("unexpected HTTP"))
    try:
        yield exchange
    finally:
        exchange.close_transport()
        exchange._close_http_client()


@pytest.fixture
def socket_peer(monkeypatch):
    requests = []
    def handler(ws):
        for raw in ws:
            req = json.loads(raw)
            requests.append(req)
            if req.get("previous_response_id") and req["input"][-1].get("output") == "expired":
                ws.send(json.dumps({"type": "error", "error": {"code": "previous_response_not_found"}}))
                continue
            rid = f"r{len(requests)}"
            if len(requests) == 1:
                output = [dict(CALL, id="fc1", status="completed")]
                ws.send(json.dumps({"type":"response.output_item.added","item":dict(output[0],arguments=""),"output_index":0}))
                ws.send(json.dumps({"type":"response.output_item.done","item":output[0],"output_index":0}))
            else:
                output = [{"type":"message","role":"assistant","content":[{"type":"output_text","text":"ok"}]}]
                ws.send(json.dumps({"type":"response.output_text.delta","delta":"ok"}))
            ws.send(json.dumps({"type":"response.completed","response":{"id":rid,"output":output,
                "image":{"context_compression":"enabled"}, "usage":{"input_tokens":120,"output_tokens":5,"input_tokens_details":{"cached_tokens":100}}}}))
    with serve(handler, "127.0.0.1", 0) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        def redirect(url, headers, timeout):
            assert url == "wss://chatgpt.com/backend-api/codex/responses"
            return connect(f"ws://127.0.0.1:{server.socket.getsockname()[1]}/responses", additional_headers=headers, proxy=None, open_timeout=timeout)
        monkeypatch.setattr(response_socket, "_connect", redirect)
        try:
            yield requests
        finally:
            server.shutdown()
            thread.join(3)


@pytest.mark.parametrize("scenario", ["delta", "changed", "expired", "tools", "switch", "fallback"])
def test_worker_loop(worker, socket_peer, scenario, monkeypatch):
    worker._make_api_call([USER], use_cache=False)
    assert socket_peer[0]["store"] is False
    assert "stream" not in socket_peer[0]
    assert worker._last_transport_metrics["cache_read_tokens"] == 100
    assert worker._last_transport_metrics["input_tokens"] == 120
    assert worker._last_transport_metrics["image_context_compression"] == "enabled"
    assert IMAGE in json.dumps(socket_peer[0])
    worker._clear_pending_response_state()
    if scenario == "fallback":
        sent = []
        def send(_transport, request):
            assert request.headers["content-encoding"] == "zstd"
            sent.append(json.loads(zstd.decompress(b"".join(request.stream))))
            return _sse({"type": "response.output_text.delta", "delta":"ok"},
                        {"type": "response.completed", "response":{"status":"completed"}})
        monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
        worker._turn_transport.ws.close()
        def unavailable(*args):
            raise OSError("no upgrade")
        monkeypatch.setattr(response_socket, "_connect", unavailable)
        worker._make_api_call([USER, REPLY, TOOL], use_cache=False)
        assert len(sent)==1
        assert sent[0]["image"] == {"context_compression": "enabled"}
        assert "previous_response_id" not in sent[0]
        assert IMAGE in json.dumps(sent[0])
        assert worker._last_transport_metrics["channel"]=="http"
        assert worker._last_transport_metrics["cache_read_tokens"] is None
        return
    if scenario == "tools":
        worker.tools = [{"type":"function","function":{"name":"grep","parameters":{"type":"object"}}}]
    if scenario == "switch":
        worker.llm_config = {**worker.llm_config, "API_KEY": "new-identity"}
    first = {"role":"user","content":"changed"} if scenario == "changed" else USER
    tool = dict(TOOL, content="expired") if scenario == "expired" else TOOL
    worker._make_api_call([first, REPLY, tool], use_cache=False)
    second = socket_peer[1]
    if scenario == "switch":
        assert "image" not in second
    else:
        assert second["image"] == {"context_compression": "enabled"}
    if scenario in ("delta", "expired"):
        assert second["previous_response_id"] == "r1"
        assert second["input"] == [{"type":"function_call_output","call_id":"c1","output":tool["content"]}]
        assert IMAGE not in json.dumps(second)
    else:
        assert "previous_response_id" not in second
    if scenario == "expired":
        assert len(socket_peer) == 3 and "previous_response_id" not in socket_peer[-1]
        assert IMAGE in json.dumps(socket_peer[-1])
    assert worker._last_transport_metrics["channel"] == "websocket"
    assert worker._last_transport_metrics["request_bytes"] > 0
    assert "upload_ms" in worker._last_transport_metrics


@pytest.mark.parametrize("encoding", ["gzip", "zstd", ""])
def test_lossless_body_and_timing(encoding):
    sent = []
    def receive(request):
        sent.append((request.headers, b"".join(request.stream)))
        return httpx.Response(200, json={})
    payload = json.dumps({"messages":[USER]}).encode()
    with instrument_client(httpx.Client(transport=httpx.MockTransport(receive))) as client:
        with RequestControl(lambda: False).activate() as control:
            control.encoding = encoding
            control.claim()
            client.post("https://example.invalid/chat/completions", content=payload,headers={"content-type":"application/json"})
    headers, data = sent[0]
    assert int(headers["content-length"]) == len(data)
    assert headers.get("content-encoding","") == encoding
    if encoding:
        assert len(data) < len(payload)
        data = (gzip if encoding == "gzip" else zstd).decompress(data)
    assert data == payload
    assert control.metrics["headers_ms"] >= control.metrics["upload_end_ms"] >= control.metrics["upload_start_ms"]


@pytest.mark.parametrize("base,protocol,kind", [
    ("https://api.deepseek.com", "openai_chat","file"),
    ("https://api.deepseek.com/anthropic","anthropic_messages","image"),
    ("https://api.anthropic.com/v1","anthropic_messages","image"),
    ("https://api.openai.com/v1","openai_responses","input_image"),
])
def test_file_reuse_and_fallback(base, protocol, kind):
    posts = []
    def send(request):
        posts.append(request)
        return httpx.Response(200, json={"id":"file-1"})
    with httpx.Client(transport=httpx.MockTransport(send)) as client, RequestControl(lambda: False).activate() as control:
        turn = TurnTransport(dict(SETTINGS, image_files=True))
        turn.bind(control, {"API_URL":base, "API_KEY":"unused", "模型名称":"deepseek-flash"}, protocol, {}, client)
        user = USER
        if protocol == "anthropic_messages":
            user = {"role": "user", "content": [{"type":"image","source":{"type":"base64","media_type":"image/png","data":IMAGE.split(",")[1]}}]}
        elif protocol == "openai_responses":
            user = {"role": "user", "content": [{"type":"input_image","image_url":IMAGE}]}
        for _ in range(2):
            projected = turn.prepare_images([user], control)
            part = projected[0]["content"][0]
            assert part["type"] == kind
            assert part.get("source",part)["file_id"] == "file-1"
        assert len(posts)==1
        assert posts[0].url.path.endswith("/files")
        assert control.file_stats["reused"]==1
        error = ValueError("invalid file_id")
        error.status_code = 400
        assert turn.downgrade(error, control)
        assert turn.prepare_images([user], control)[0] == user
        assert IMAGE in json.dumps(USER)


def _sse(*events, headers=None):
    raw = "".join(f"data: {json.dumps(event)}\n\n" for event in events) + "data: [DONE]\n\n"
    return httpx.Response(200, content=raw, headers={"content-type":"text/event-stream", **(headers or {})})


@pytest.mark.parametrize("scenario", ["implicit", "explicit", "rejected", "unadvertised"])
def test_chat_sdk_cache_and_gzip(worker, monkeypatch, scenario):
    worker.llm_config = {**worker.llm_config, "协议入口":"transport:openai_chat", "API_URL":"https://gateway.invalid/v1"}
    if scenario in ("explicit", "rejected"):
        worker._turn_transport.settings["gzip_hosts"]="gateway.invalid"
    requests = []
    def send(_transport, request):
        assert request.url.path == "/v1/chat/completions"
        body = b"".join(request.stream)
        compressed = request.headers.get("content-encoding")=="gzip"
        requests.append((compressed, gzip.decompress(body) if compressed else body))
        if scenario=="rejected" and len(requests)==1:
            return httpx.Response(415, json={"error":{"message":"unsupported content encoding"}})
        return _sse({"choices":[{"index":0,"delta":{"content":"ok"}}]},
                    {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}],
                     "usage":{"prompt_tokens":120,"completion_tokens":2,"total_tokens":122,
                              "prompt_tokens_details":{"cached_tokens":0}}},
                    headers={"accept-encoding":"gzip;q=0" if scenario=="unadvertised" else "gzip"})
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    for _ in range(2):
        worker._clear_pending_response_state()
        worker._make_api_call([USER], use_cache=False)
        assert worker._last_transport_metrics["cache_read_tokens"]==0
    assert [flag for flag,_ in requests] == {"implicit":[False,True],"explicit":[True,True],
        "rejected":[True,False,False],"unadvertised":[False,False]}[scenario]
    assert len({body for _,body in requests}) == 1
    assert IMAGE.encode() in requests[0][1]
    assert b"previous_response_id" not in requests[0][1]
