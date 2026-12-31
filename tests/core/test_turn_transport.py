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
from plugins.model_backend.inference.session import SessionModel
from plugins.model_backend.inference.turn_transport import TurnTransport
from plugins.storage_backend.utils.token_usage_stats import _cache_totals
from plugins.model_backend.registries.stream_sink_registry import StreamSinkRegistry
from plugins.model_backend.registries.transport_registry import TransportRegistry

CODEX = "https://chatgpt.com/backend-api/codex"
SETTINGS = dict(responses_websocket=True, websocket_hosts="", gzip_hosts="", image_files=False, image_kib=0)
IMAGE = "data:image/png;base64," + base64.b64encode(b"example" * 10000).decode()
USER = {"role": "user", "content": [{"type": "image_url", "image_url": {"url": IMAGE}}]}
CALL = {"type": "function_call", "name": "read", "arguments": '{"path":"x"}', "call_id": "c1"}
REPLY = {
    "role": "assistant",
    "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "read", "arguments": '{"path": "x"}'}}],
}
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
    import_module("plugins.system-stream-sinks.stream_sinks.openai_chat").register(
        {"model.stream.register": sinks.register}
    )
    cfg = {
        "模型名称": "gpt-6.2-sol",
        "API_URL": CODEX,
        "API_KEY": "unused",
        "协议入口": "transport:openai_responses",
        "context_limit": 65536,
        "声明_支持图像": True,
    }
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
            if "image" in req:
                ws.send(json.dumps({"type": "error", "error": {"message": "Unsupported parameter: image"}}))
                continue
            if req.get("previous_response_id") and (
                req["input"][-1].get("output") == "expired"
                or req["input"][-1].get("content") == [{"type": "input_text", "text": "expired"}]
            ):
                ws.send(json.dumps({"type": "error", "error": {"code": "previous_response_not_found"}}))
                continue
            rid = f"r{len(requests)}"
            if len(requests) == 1:
                output = [dict(CALL, id="fc1", status="completed")]
                ws.send(
                    json.dumps(
                        {"type": "response.output_item.added", "item": dict(output[0], arguments=""), "output_index": 0}
                    )
                )
                ws.send(json.dumps({"type": "response.output_item.done", "item": output[0], "output_index": 0}))
            else:
                output = [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "ok"}]}]
                ws.send(json.dumps({"type": "response.output_text.delta", "delta": "ok"}))
            ws.send(
                json.dumps(
                    {
                        "type": "response.completed",
                        "response": {
                            "id": rid,
                            "output": output,
                            "image": {"context_compression": "enabled"},
                            "usage": {
                                "input_tokens": 120,
                                "output_tokens": 5,
                                "input_tokens_details": {"cached_tokens": 100},
                            },
                        },
                    }
                )
            )

    with serve(handler, "127.0.0.1", 0, max_size=8 * 1024 * 1024) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def redirect(url, headers, timeout):
            assert url == "wss://chatgpt.com/backend-api/codex/responses"
            return connect(
                f"ws://127.0.0.1:{server.socket.getsockname()[1]}/responses",
                additional_headers=headers,
                proxy=None,
                open_timeout=timeout,
            )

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
    message = {"role": "assistant", "token_usage": {"input": 120, "limit": 65536, "turn_cost": {"usd": 0.1}}}
    SessionModel.attach_response_metadata(worker, message)
    metrics = message["_model_transport"]
    assert metrics["channel"] == "websocket"
    assert metrics["upload_end_ms"] <= metrics["first_event_ms"] <= metrics["first_tool_ms"]
    assert "first_text_ms" not in metrics
    assert "text_dispatch_ms" not in metrics
    assert message["token_usage"]["limit"] == 65536
    assert message["token_usage"]["turn_cost"] == {"usd": 0.1}
    assert _cache_totals(message["token_usage"], 120) == (100, 0, 20, 0)
    worker._clear_pending_response_state()
    if scenario == "fallback":
        sent = []

        def send(_transport, request):
            assert request.headers["content-encoding"] == "zstd"
            sent.append(json.loads(zstd.decompress(b"".join(request.stream))))
            return _sse(
                {"type": "response.output_text.delta", "delta": "ok"},
                {"type": "response.completed", "response": {"status": "completed"}},
            )

        monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
        worker._turn_transport.ws.close()

        def unavailable(*args):
            raise OSError("no upgrade")

        monkeypatch.setattr(response_socket, "_connect", unavailable)
        worker._make_api_call([USER, REPLY, TOOL], use_cache=False)
        assert len(sent) == 1
        assert "image" not in sent[0]
        assert "image_context_compression" not in worker._last_transport_metrics
        assert "previous_response_id" not in sent[0]
        assert IMAGE in json.dumps(sent[0])
        assert worker._last_transport_metrics["channel"] == "http"
        assert worker._last_transport_metrics["cache_read_tokens"] is None
        return
    if scenario == "tools":
        worker.tools = [{"type": "function", "function": {"name": "grep", "parameters": {"type": "object"}}}]
    if scenario == "switch":
        worker.llm_config = {**worker.llm_config, "API_KEY": "new-identity"}
    first = {"role": "user", "content": "changed"} if scenario == "changed" else USER
    tool = dict(TOOL, content="expired") if scenario == "expired" else TOOL
    worker._make_api_call([first, REPLY, tool], use_cache=False)
    second = socket_peer[1]
    assert all("image" not in request for request in socket_peer)
    if scenario in ("delta", "expired"):
        assert second["previous_response_id"] == "r1"
        assert second["input"] == [{"type": "function_call_output", "call_id": "c1", "output": tool["content"]}]
        assert IMAGE not in json.dumps(second)
    else:
        assert "previous_response_id" not in second
    if scenario == "expired":
        assert len(socket_peer) == 3 and "previous_response_id" not in socket_peer[-1]
        assert IMAGE in json.dumps(socket_peer[-1])
    assert worker._last_transport_metrics["channel"] == "websocket"
    assert worker._last_transport_metrics["request_bytes"] > 0
    assert "upload_ms" in worker._last_transport_metrics


def test_text_tool_loop_never_echoes_image_metadata(worker, socket_peer):
    text = {"role": "user", "content": "check"}
    worker._make_api_call([text], use_cache=False)
    assert worker._last_transport_metrics["image_context_compression"] == "enabled"
    worker._clear_pending_response_state()
    worker._make_api_call([text, REPLY, TOOL], use_cache=False)
    assert len(socket_peer) == 2
    assert "image" not in socket_peer[1]
    assert socket_peer[1]["previous_response_id"] == "r1"
    assert worker._last_transport_metrics["attempts"] == 1
    assert "".join(worker._response_chunks) == "ok"


@pytest.mark.parametrize("encoding", ["gzip", "zstd", ""])
def test_lossless_body_and_timing(encoding):
    sent = []

    def receive(request):
        sent.append((request.headers, b"".join(request.stream)))
        return httpx.Response(200, json={})

    payload = json.dumps({"messages": [USER]}).encode()
    with instrument_client(httpx.Client(transport=httpx.MockTransport(receive))) as client:
        with RequestControl(lambda: False).activate() as control:
            control.encoding = encoding
            control.claim()
            client.post(
                "https://example.invalid/chat/completions",
                content=payload,
                headers={"content-type": "application/json"},
            )
    headers, data = sent[0]
    assert int(headers["content-length"]) == len(data)
    assert headers.get("content-encoding", "") == encoding
    if encoding:
        assert len(data) < len(payload)
        data = (gzip if encoding == "gzip" else zstd).decompress(data)
    assert data == payload
    assert control.metrics["headers_ms"] >= control.metrics["upload_end_ms"] >= control.metrics["upload_start_ms"]


@pytest.mark.parametrize(
    "base,protocol,kind",
    [
        ("https://api.deepseek.com", "openai_chat", "file"),
        ("https://api.deepseek.com/anthropic", "anthropic_messages", "image"),
        ("https://api.anthropic.com/v1", "anthropic_messages", "image"),
        ("https://api.openai.com/v1", "openai_responses", "input_image"),
    ],
)
def test_file_reuse_and_fallback(base, protocol, kind):
    posts = []

    def send(request):
        posts.append(request)
        return httpx.Response(200, json={"id": "file-1"})

    with (
        httpx.Client(transport=httpx.MockTransport(send)) as client,
        RequestControl(lambda: False).activate() as control,
    ):
        turn = TurnTransport(dict(SETTINGS, image_files=True))
        turn.bind(control, {"API_URL": base, "API_KEY": "unused", "模型名称": "deepseek-flash"}, protocol, {}, client)
        user = USER
        if protocol == "anthropic_messages":
            user = {
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {"type": "base64", "media_type": "image/png", "data": IMAGE.split(",")[1]},
                    }
                ],
            }
        elif protocol == "openai_responses":
            user = {"role": "user", "content": [{"type": "input_image", "image_url": IMAGE}]}
        for _ in range(2):
            projected = turn.prepare_images([user], control)
            part = projected[0]["content"][0]
            assert part["type"] == kind
            assert part.get("source", part)["file_id"] == "file-1"
        assert len(posts) == 1
        assert posts[0].url.path.endswith("/files")
        assert control.file_stats["reused"] == 1
        error = ValueError("invalid file_id")
        error.status_code = 400
        assert turn.downgrade(error, control)
        assert turn.prepare_images([user], control)[0] == user
        assert IMAGE in json.dumps(USER)


def _sse(*events, headers=None):
    raw = "".join(f"data: {json.dumps(event)}\n\n" for event in events) + "data: [DONE]\n\n"
    return httpx.Response(200, content=raw, headers={"content-type": "text/event-stream", **(headers or {})})


@pytest.mark.parametrize("scenario", ["implicit", "explicit", "rejected", "unadvertised"])
def test_chat_sdk_cache_and_gzip(worker, monkeypatch, scenario):
    worker.llm_config = {
        **worker.llm_config,
        "协议入口": "transport:openai_chat",
        "API_URL": "https://gateway.invalid/v1",
    }
    if scenario in ("explicit", "rejected"):
        worker._turn_transport.settings["gzip_hosts"] = "gateway.invalid"
    requests = []

    def send(_transport, request):
        assert request.url.path == "/v1/chat/completions"
        body = b"".join(request.stream)
        compressed = request.headers.get("content-encoding") == "gzip"
        requests.append((compressed, gzip.decompress(body) if compressed else body))
        if scenario == "rejected" and len(requests) == 1:
            return httpx.Response(415, json={"error": {"message": "unsupported content encoding"}})
        return _sse(
            {"choices": [{"index": 0, "delta": {"content": "ok"}}]},
            {
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                "usage": {
                    "prompt_tokens": 120,
                    "completion_tokens": 2,
                    "total_tokens": 122,
                    "prompt_tokens_details": {"cached_tokens": 0},
                },
            },
            headers={"accept-encoding": "gzip;q=0" if scenario == "unadvertised" else "gzip"},
        )

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    for _ in range(2):
        worker._clear_pending_response_state()
        worker._make_api_call([USER], use_cache=False)
        assert worker._last_transport_metrics["cache_read_tokens"] == 0
        message = {"token_usage": {"input": 120}}
        SessionModel.attach_response_metadata(worker, message)
        assert _cache_totals(message["token_usage"], 120) == (0, 0, 120, 0)
    assert [flag for flag, _ in requests] == {
        "implicit": [False, True],
        "explicit": [True, True],
        "rejected": [True, False, False],
        "unadvertised": [False, False],
    }[scenario]
    assert len({body for _, body in requests}) == 1
    assert IMAGE.encode() in requests[0][1]
    assert b"previous_response_id" not in requests[0][1]


def test_large_loop_and_observer(worker, socket_peer):
    # 模拟六张历史大图、一次工具调用和下一次继续请求。
    image = "data:image/png;base64," + base64.b64encode(b"x" * 762500).decode()
    user = {"role": "user", "content": [{"type": "image_url", "image_url": {"url": image}} for _ in range(6)]}
    worker.session_id = "offline-transport"
    history = [user]
    sizes = []
    for step in ([], [REPLY, TOOL], [{"role": "assistant", "content": "ok"}, {"role": "user", "content": "continue"}]):
        history += step
        worker._clear_pending_response_state()
        worker._make_api_call(history, use_cache=False)
        sizes.append(worker._last_transport_metrics["request_bytes"])
        if step:
            assert worker._last_request_cache_stats.prefix["change"] == "append"
    assert sizes[0] > 6_100_000 and max(sizes[1:]) < 1024
    assert [r.get("previous_response_id") for r in socket_peer] == [None, "r1", "r2"]
    assert [len(r["input"]) for r in socket_peer] == [1, 1, 1]
    print("wire_json_bytes", sizes)


def test_unknown_cache_usage_is_not_a_miss(worker, monkeypatch):
    worker.llm_config = {
        **worker.llm_config,
        "协议入口": "transport:openai_chat",
        "API_URL": "https://gateway.invalid/v1",
    }

    def send(_transport, request):
        return _sse(
            {"choices": [{"index": 0, "delta": {"content": "ok"}}]},
            {
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 2, "total_tokens": 122},
            },
        )

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    worker._make_api_call([USER], use_cache=False)
    message = {"token_usage": {"input": 120}}
    SessionModel.attach_response_metadata(worker, message)
    assert message["_model_transport"]["cache_read_tokens"] is None
    assert _cache_totals(message["token_usage"], 120) == (0, 0, 0, 120)


def _large_uri(mode="RGB", color="white", *, orientation=None):
    from io import BytesIO

    from PIL import Image

    buf = BytesIO()
    exif = Image.Exif()
    if orientation:
        exif[274] = orientation
    with Image.new(mode, (1700, 256), color) as image:
        image.save(buf, format="PNG", compress_level=0, exif=exif)
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def test_chat_batch_wire_savings_preserve_sources_and_detail(worker, monkeypatch):
    from io import BytesIO

    from PIL import Image

    worker.llm_config = dict(worker.llm_config, 协议入口="transport:openai_chat", API_URL="https://gateway.invalid/v1")
    source = _large_uri("RGBA", (210, 220, 230, 255), orientation=6)
    transparent = _large_uri("RGBA", (110, 125, 150, 128))
    images = [dict(url=source), dict(url=source, detail="high"), dict(url=transparent)]
    msg = dict(role="user", content=[dict(type="image_url", image_url=img.copy()) for img in images])
    received = []

    def send(_transport, request):
        received.extend(b["image_url"] for b in json.loads(request.content)["messages"][-1]["content"])
        return _sse({"choices": [{"index": 0, "delta": {"content": "ok"}, "finish_reason": "stop"}]})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    worker._make_api_call([msg], use_cache=False)
    assert [b["image_url"] for b in msg["content"]] == images
    assert received[1:] == images[1:]
    assert received[0]["url"].startswith("data:image/jpeg;base64,")
    with Image.open(BytesIO(base64.b64decode(received[0]["url"].split(",")[1]))) as image:
        assert image.height == 1568 and image.width < 256
    stats = worker._last_transport_metrics["image_projection"]
    assert stats["count"] == 3 and stats["elapsed_ms"] >= 0
    assert stats["before_bytes"] == sum(len(i["url"]) for i in images)
    assert stats["after_bytes"] == sum(len(i["url"]) for i in received)


def test_large_images_only_optimized_in_same_chat_user_message(worker):
    uri = _large_uri()
    part = dict(type="image_url", image_url=dict(url=uri))
    single = dict(role="user", content=[part])
    batch = dict(role="user", content=[part, part])
    tool = dict(batch, role="tool")
    turn = worker._turn_transport
    turn.request_protocol = "openai_responses"
    assert worker._materialize_for_send([batch]) == [batch]
    turn.request_protocol = "openai_chat"
    assert worker._materialize_for_send([single, single, tool]) == [single, single, tool]
    first = worker._materialize_for_send([batch])[0]
    assert first != batch and worker._materialize_for_send([batch, single])[0] == first
    turn.settings["smart_batch_images"] = False
    assert worker._materialize_for_send([batch]) == [batch]


def test_image_projection_stable_and_optional(worker):
    from io import BytesIO
    from PIL import Image

    buf = BytesIO()
    Image.new("RGB", (256, 256), "white").save(buf, format="PNG", compress_level=0)
    uri = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    history = [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": uri}}]}]
    assert worker._materialize_for_send(history) == history
    worker._turn_transport.settings["image_kib"] = 16
    first = worker._materialize_for_send(history)[0]
    assert first["content"][0]["image_url"]["url"].startswith("data:image/jpeg")
    assert worker._materialize_for_send([*history, USER])[0] == first
    assert history[0]["content"][0]["image_url"]["url"] == uri


@pytest.mark.parametrize("kind", ["oversize", "timeout", "after_output"])
def test_only_retry_explicit_rejection_before_output(worker, monkeypatch, kind):
    from websockets.exceptions import ConnectionClosedError
    from websockets.frames import Close

    from plugins.model_backend.contracts.request_control import ResponseTimeout
    from plugins.model_backend.contracts.stream_sink import StreamInterruptedError

    sent = []

    class Socket:
        socket = None

        def close(self):
            pass

        def send(self, body, text):
            sent.append("ws")

        def recv(self, **kwargs):
            if kind == "timeout":
                raise TimeoutError
            if kind == "after_output" and len(sent) == 1:
                sent.append("output")
                return b'{"type":"response.output_text.delta","delta":"ok"}'
            raise ConnectionClosedError(Close(1009, "too big"), None)

    def send(_transport, request):
        sent.append("http")
        return _sse(
            {"type": "response.output_text.delta", "delta": "ok"},
            {"type": "response.completed", "response": {"status": "completed"}},
        )

    monkeypatch.setattr(response_socket, "_connect", lambda *a: Socket())
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    if kind == "oversize":
        worker._make_api_call([USER], use_cache=False)
        assert sent == ["ws", "http"]
        assert worker._last_transport_metrics["attempts"] == 2
    else:
        with pytest.raises(ResponseTimeout if kind == "timeout" else StreamInterruptedError):
            worker._make_api_call([USER], use_cache=False)
        assert sent == (["ws"] if kind == "timeout" else ["ws", "output"])


def test_chat_files_sdk_reuses_id_only_on_supported_route(worker, monkeypatch):
    worker._turn_transport.settings["image_files"] = True
    uploads, messages = [], []

    def send(_transport, request):
        if request.url.path == "/files":
            uploads.append(request.url.host)
            return httpx.Response(200, json={"id": "file-1"})
        messages.append(json.loads(b"".join(request.stream))["messages"])
        return _sse(
            {"choices": [{"index": 0, "delta": {"content": "ok"}}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        )

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    for base in ("https://api.deepseek.com", "https://api.deepseek.com", "https://gateway.invalid/v1"):
        worker.llm_config = {
            **worker.llm_config,
            "协议入口": "transport:openai_chat",
            "API_URL": base,
            "模型名称": "deepseek-flash",
        }
        worker._clear_pending_response_state()
        worker._make_api_call([USER], use_cache=False)
    assert uploads == ["api.deepseek.com"]
    assert messages[0] == messages[1]
    assert messages[0][0]["content"] == [{"type": "file", "file_id": "file-1"}]
    assert IMAGE in json.dumps(messages[2])


@pytest.mark.parametrize("base", ["https://api.openai.com/v1", "https://api.deepseek.com"])
def test_official_chat_reads_cache_from_final_usage_chunk(base, worker, monkeypatch):
    worker.llm_config = {**worker.llm_config, "协议入口": "transport:openai_chat", "API_URL": base}

    def send(_transport, request):
        body = json.loads(b"".join(request.stream))
        assert body["stream_options"] == {"include_usage": True}
        cache = (
            {"prompt_cache_hit_tokens": 100}
            if "deepseek" in base
            else {"prompt_tokens_details": {"cached_tokens": 100}}
        )
        return _sse(
            {"choices": [{"index": 0, "delta": {"content": "ok"}}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
            {"choices": [], "usage": {"prompt_tokens": 120, "completion_tokens": 2, "total_tokens": 122, **cache}},
        )

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    worker._make_api_call([USER], use_cache=False)
    assert worker._last_transport_metrics["cache_read_tokens"] == 100


@pytest.mark.parametrize("held", [True, False])
def test_first_text_and_reasoning_are_independent(worker, monkeypatch, held):
    from plugins.session_backend.core.conversation.message_content import normalize_message
    from plugins.storage_backend.store.serde import deserialize, serialize

    worker.llm_config = {
        **worker.llm_config,
        "协议入口": "transport:openai_chat",
        "API_URL": "https://gateway.invalid/v1",
    }
    worker._hold_delivery = held
    seen = []
    worker.content_received.connect(lambda text: seen.append(text), mode="direct")

    class Events(httpx.SyncByteStream):
        def __iter__(self):
            for delta in [{"role": "assistant"}, {"reasoning_content": "想"}, {"content": "首"}, {"content": "字"}]:
                yield f"data: {json.dumps({'choices': [{'index': 0, 'delta': delta}]})}\n\n".encode()
                if delta.get("content") == "首":
                    assert seen == ([] if held else ["首"])
            yield b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'

    def send(_transport, request):
        list(request.stream)
        return httpx.Response(200, stream=Events(), headers={"content-type": "text/event-stream"})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    worker._make_api_call([USER], use_cache=False)
    m = {"role": "assistant", "content": "首字"}
    SessionModel.attach_response_metadata(worker, m)
    saved = deserialize(serialize([normalize_message(m)]))[0]
    phases = saved["_model_transport"]
    assert phases["upload_end_ms"] <= phases["headers_ms"] <= phases["first_stream_event_ms"]
    assert phases["first_stream_event_ms"] <= phases["first_reasoning_ms"] <= phases["first_text_ms"]
    assert phases["after_upload_to_text_ms"] >= 0
    assert phases["before_submit_ms"] >= 0
    if held:
        assert phases["delivery_held"] and "text_dispatch_ms" not in phases and not seen
    else:
        assert phases["text_dispatch_ms"] >= phases["first_text_ms"]
        assert "".join(seen) == "首字"


@pytest.mark.parametrize("expiry,expected", [(5.0, 60.0), (12.0, 12.0), (None, None)])
def test_keepalive_preserves_custom_limits(expiry, expected):
    with instrument_client(httpx.Client(trust_env=False, limits=httpx.Limits(keepalive_expiry=expiry))) as client:
        assert client._transport._pool._keepalive_expiry == expected


def test_session_lease_drops_pending_tool_and_checks_auth(worker, socket_peer, monkeypatch):
    from plugins.model_backend.inference import warm_channels

    monkeypatch.setattr(warm_channels, "idle", warm_channels.IdleChannels())
    monkeypatch.setattr(turn_transport, "_settings", lambda: SETTINGS.copy())
    worker.close_transport()
    worker.session_id = "same-session"
    worker.prime_transport()
    worker._make_api_call([USER], use_cache=False)
    ws = worker._turn_transport.ws
    client = worker._http_client
    assert ws.response_id
    worker.release_transport()
    worker.close_transport()
    assert ws.socket and ws.response_id is None and not ws.baseline
    assert worker._http_client is None
    other = ModelExchange(messages=[], session_messages=[], llm_config=worker.llm_config, session_id=worker.session_id)
    try:
        other.prime_transport()
        other._make_api_call([USER, REPLY, TOOL], use_cache=False)
        assert other._turn_transport.ws is ws
        assert other._http_client is client
        assert other._last_transport_metrics["reused_client"]
        assert "previous_response_id" not in socket_peer[-1]
        assert len(socket_peer[-1]["input"]) == 3
        assert not warm_channels.idle.idle
        other.release_transport()
        other.close_transport()
        other.llm_config = dict(other.llm_config, API_KEY="changed")
        other.prime_transport()
        other._make_api_call([USER], use_cache=False)
        assert other._http_client is not client
        assert other._turn_transport.ws is not ws
    finally:
        other.close_transport()
        other._close_http_client()
        for key in list(warm_channels.idle.idle):
            old_client, old_ws = warm_channels.idle.take(key)
            old_ws.close()
            old_client.close()


@pytest.mark.parametrize("scenario", ["append", "edited", "disabled", "settings", "reconnect", "expired"])
def test_codex_followup_on_same_connection_only(worker, socket_peer, monkeypatch, scenario):
    from plugins.model_backend.inference import warm_channels

    monkeypatch.setattr(warm_channels, "idle", warm_channels.IdleChannels())
    monkeypatch.setattr(turn_transport, "_settings", lambda: dict(SETTINGS, codex_followup=scenario != "disabled"))
    worker.close_transport()
    worker.session_id = "same-image-session"
    worker.prime_transport()
    worker._make_api_call([USER], use_cache=False)
    worker._clear_pending_response_state()
    worker._make_api_call([USER, REPLY, TOOL], use_cache=False)
    ws = worker._turn_transport.ws
    worker.release_transport()
    worker.close_transport()
    assert bool(ws.response_id) == (scenario != "disabled")
    if scenario == "reconnect":
        ws.close()
    other = ModelExchange(messages=[], session_messages=[], llm_config=worker.llm_config, session_id=worker.session_id)
    try:
        other.prime_transport()
        if scenario == "settings":
            other.tools = [{"type": "function", "function": {"name": "another", "parameters": {"type": "object"}}}]
        answer = {"role": "assistant", "content": "changed" if scenario == "edited" else "ok"}
        question = {"role": "user", "content": "expired" if scenario == "expired" else "follow up"}
        other._make_api_call([USER, REPLY, TOOL, answer, question], use_cache=False)
        if scenario in ("append", "expired"):
            assert socket_peer[2]["previous_response_id"] == "r2"
            assert len(socket_peer[2]["input"]) == 1
            assert IMAGE not in json.dumps(socket_peer[2])
        if scenario != "append":
            assert "previous_response_id" not in socket_peer[-1]
            assert IMAGE in json.dumps(socket_peer[-1])
            assert len(socket_peer[-1]["input"]) == 5
        assert len(socket_peer) == (4 if scenario == "expired" else 3)
        assert "".join(other._response_chunks) == "ok"
    finally:
        other.close_transport()
        other._close_http_client()


@pytest.mark.parametrize("reject", [False, True])
def test_chat_cache_routing_is_stable_and_optional(worker, monkeypatch, reject):
    worker.session_id = "private-session"
    worker.llm_config.update({"协议入口": "transport:openai_chat", "API_URL": "https://gateway.invalid/v1"})
    worker._turn_transport.settings["prompt_cache_hosts"] = "gateway.invalid"
    bodies = []

    def send(_transport, request):
        body = json.loads(b"".join(request.stream))
        bodies.append(body)
        if reject and len(bodies) == 1:
            return httpx.Response(400, json={"error": {"message": "Unsupported parameter: prompt_cache_key"}})
        return _sse({"choices": [{"index": 0, "delta": {"content": "ok"}, "finish_reason": "stop"}]})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    for _ in range(2):
        worker._clear_pending_response_state()
        worker._make_api_call([USER], use_cache=False)
    assert "private-session" not in bodies[0]["prompt_cache_key"]
    if reject:
        assert len(bodies) == 3
        assert all("prompt_cache_key" not in b for b in bodies[1:])
    else:
        assert bodies[0] == bodies[1]
    worker.llm_config["prompt_cache_key"] = "user-key"
    worker._make_api_call([USER], use_cache=False)
    assert bodies[-1]["prompt_cache_key"] == "user-key"
    assert all(b["messages"] == bodies[0]["messages"] for b in bodies)


def test_prewarm_only_sends_empty_input_and_accepts_metadata(monkeypatch):
    from unittest.mock import Mock

    ws = response_socket.ResponsesSocket()
    ws.socket = Mock()
    events = iter([
        {"type": "codex.rate_limits"},
        {"type": "response.created"},
        {"type": "responsesapi.websocket_timing"},
        {"type": "response.completed", "response": {"id": "prepared", "output": []}},
    ])
    monkeypatch.setattr(ws, "_recv", lambda control: next(events))
    ws.prewarm({"model": "test", "store": False}, RequestControl(lambda: False))
    assert json.loads(ws.socket.send.call_args.args[0]) == {
        "type": "response.create", "model": "test", "input": [], "store": False, "generate": False
    }
    assert ws.response_id == "prepared"
    ws.close()


def test_cache_routing_requires_exact_https_host():
    turn = TurnTransport(dict(SETTINGS, prompt_cache_hosts="example.com"))
    for base in ("http://example.com", "https://sub.example.com", "https://example.com.fake"):
        cfg = {"API_URL": base}
        turn.bind(RequestControl(lambda: False), cfg, "openai_responses", {}, None)
        turn.select_cache_key("private", cfg)
        assert turn.cache_key is None


@pytest.mark.parametrize(
    "scenario", ["final", "commentary", "unknown", "incomplete", "failed", "tool", "empty", "over_limit"]
)
def test_followup_requires_complete_final_answer(scenario):
    from types import SimpleNamespace

    ws = response_socket.ResponsesSocket()
    ws.socket = SimpleNamespace(socket=None)
    ws.response_id = "prior"
    message = dict(
        type="message", role="assistant", phase="final_answer", content=[dict(type="output_text", text="ok")]
    )
    output = [dict(type="reasoning"), message]
    response = dict(id="next", output=output, status="completed")
    if scenario in ("commentary", "unknown"):
        message["phase"] = scenario
    elif scenario == "incomplete":
        message["status"] = scenario
    elif scenario == "failed":
        response["status"] = scenario
    elif scenario == "tool":
        output.insert(1, CALL)
    elif scenario == "empty":
        output.append(dict(message, content=[]))
    event = {"type": "response.completed", "response": response}
    baseline = (b"input",) * (4096 if scenario == "over_limit" else 1)
    events = response_socket._SocketEvents(ws, event, RequestControl(lambda: False), b"settings", baseline)
    assert list(events) == [event]
    ws.end_turn(True)
    assert ws.followup == (scenario == "final")
    assert ws.response_id == ("next" if scenario == "final" else None)


@pytest.mark.parametrize("age,expected", [(5, 300), (2690, 10)])
def test_codex_followup_deadline_respects_connection_age(monkeypatch, age, expected):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from plugins.model_backend.inference import warm_channels

    now = [3000]
    monkeypatch.setattr(warm_channels, "time", SimpleNamespace(monotonic=lambda: now[0]))
    pool = warm_channels.IdleChannels()
    ws = response_socket.ResponsesSocket()
    ws.used, ws.opened = now[0], now[0] - age
    ws.final_answer, ws.response_id = True, "r1"
    ws.end_turn(True)
    client = Mock()
    pool.put("session", (client, ws))
    assert pool.idle["session"][0] == now[0] + expected
    now[0] += expected
    assert pool.take("session") is None
    assert ws.response_id is None and not ws.followup
    client.close.assert_called_once()


def test_idle_channels_exclusive_capacity_and_expiry():
    from unittest.mock import Mock

    from plugins.model_backend.inference import warm_channels

    pool = warm_channels.IdleChannels(limit=1)
    first, second = (Mock(), Mock()), (Mock(), Mock())
    pool.put("a", first)
    pool.put("b", second)
    assert all(resource.close.called for resource in first)
    assert pool.take("a") is None
    assert pool.take("b") is second
    assert pool.take("b") is None
    assert not any(resource.close.called for resource in second)
    expired = threading.Event()
    second[1].close.side_effect = expired.set
    pool.ttl = 0.01
    pool.put("b", second)
    assert expired.wait(2)
    assert pool.take("b") is None


def test_lease_identity_isolated_by_proxy_headers_model_and_session():
    from plugins.model_backend.inference.warm_channels import identity

    def key(session="s", model="m", header="a", proxy=1):
        return identity(session, {"模型名称": model}, "openai_chat", {"X-Account": header}, False, proxy, SETTINGS)

    assert len({key(), key(session="t"), key(model="n"), key(header="b"), key(proxy=2)}) == 5


def test_responses_cache_key_is_stable_across_tool_calls(worker, socket_peer):
    worker.session_id = "private-session"
    worker._turn_transport.settings["prompt_cache_hosts"] = "chatgpt.com"
    worker._make_api_call([USER], use_cache=False)
    worker._clear_pending_response_state()
    worker._make_api_call([USER, REPLY, TOOL], use_cache=False)
    assert socket_peer[0]["prompt_cache_key"] == socket_peer[1]["prompt_cache_key"]
    assert "private-session" not in socket_peer[0]["prompt_cache_key"]
    assert socket_peer[1]["previous_response_id"] == "r1"
    worker.llm_config.update(prompt_cache_key="explicit", prompt_cache_retention="24h")
    worker._clear_pending_response_state()
    worker._make_api_call([USER], use_cache=False)
    assert socket_peer[-1]["prompt_cache_key"] == "explicit"
    assert socket_peer[-1]["prompt_cache_retention"] == "24h"
    assert "previous_response_id" not in socket_peer[-1]
