"""模型请求经过真实传输插件和 SDK，只在底层模拟超时、断流、代理和服务端状态。"""

import json
import threading
import time
from importlib import import_module

import httpx
import openai
import pytest

from plugins.model_backend.inference.request import collect_summary
from plugins.model_backend.inference.model_exchange import ModelExchange
from plugins.runtime_bridge.execution.delegation import SubAgentExecutor
from plugins.context_pipeline.contracts.context_policy import SummaryRequest
from plugins.model_backend.contracts.request_control import RequestControl, RequestDeadline, UploadTimeout
from plugins.model_backend.contracts.stream_sink import StreamInterruptedError
from plugins.model_backend.registries.stream_sink_registry import StreamSinkRegistry
from plugins.model_backend.registries.transport_registry import TransportRegistry

PROTOCOLS = ("anthropic_messages", "openai_chat", "openai_responses")
MESSAGES = [{"role": "user", "content": "问题"}]


def config(protocol):
    return {
        "模型名称": "claude-sonnet-4-6" if protocol == "anthropic_messages" else "gpt-4o",
        "API_URL": "https://example.invalid/v1",
        "API_KEY": "unused",
        "协议入口": "transport:" + protocol,
        "context_limit": 32768,
    }


@pytest.fixture
def protocols(monkeypatch, qapp):
    transports = TransportRegistry()
    sinks = StreamSinkRegistry()
    monkeypatch.setattr(TransportRegistry, "get_instance", staticmethod(lambda: transports))
    monkeypatch.setattr(StreamSinkRegistry, "get_instance", staticmethod(lambda: sinks))
    for name in PROTOCOLS:
        import_module("plugins.system-transports.transports." + name).register({"model.transport.register": transports.register})
    import_module("plugins.system-stream-sinks.stream_sinks.openai_chat").register({"model.stream.register": sinks.register})
    return transports


def worker_for(cfg):
    return ModelExchange(messages=[], session_messages=[], llm_config=cfg)


@pytest.mark.parametrize("protocol", PROTOCOLS)
@pytest.mark.parametrize("caller", ("main", "subagent", "summary"))
def test_write_timeouts_share_one_budget(protocols, monkeypatch, protocol, caller):
    requests = []
    cfg = config(protocol)

    def send(_transport, request):
        requests.append(request)
        raise httpx.WriteTimeout("write timed out", request=request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    monkeypatch.setattr(time, "sleep", lambda _: None)
    if caller == "main":
        worker = worker_for(cfg)
        ui = []
        retries = []
        worker.retry_status.connect(lambda *args: retries.append(args[1:3]))
        worker.error_occurred.connect(ui.append)
        try:
            with pytest.raises((UploadTimeout, openai.APITimeoutError)) as caught:
                worker._make_api_call(MESSAGES, use_cache=False)
            worker._handle_error(caught.value)
            assert len(ui) == 1 and "上传超时" in ui[0]
            assert retries == [(1, 1)]
        finally:
            worker._close_http_client()
    elif caller == "subagent":
        agent = SubAgentExecutor(
            task_id="s", agent_name="build", task_description="test", llm_config=cfg, agent_manager=None
        )
        try:
            with pytest.raises((UploadTimeout, openai.APITimeoutError)):
                agent._make_api_call(MESSAGES)
        finally:
            if agent._model_channel:
                agent._model_channel.close()
    else:
        assert collect_summary(SummaryRequest(MESSAGES, 128), cfg, protocols.resolve(protocol), lambda: False) == ""
    assert len(requests) == 2


@pytest.mark.parametrize("protocol", PROTOCOLS)
def test_upload_is_bounded_and_cancel_stops_replay(protocols, monkeypatch, protocol):
    cfg = config(protocol)
    worker = worker_for(cfg)
    sent = []
    text = "上传" * 8000

    def send(_transport, request):
        sent.append(request)
        chunks = list(request.stream)
        assert len(chunks) > 1 and max(map(len, chunks)) <= 16384
        assert int(request.headers["content-length"]) == sum(map(len, chunks))
        assert "transfer-encoding" not in request.headers
        assert text.encode() in b"".join(chunks)
        worker.cancel()
        raise httpx.WriteTimeout("timed out", request=request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    try:
        assert worker._make_api_call([{"role": "user", "content": text}], use_cache=False) == (None, None)
    finally:
        worker._close_http_client()
    assert len(sent) == 1


@pytest.mark.parametrize("protocol", PROTOCOLS)
@pytest.mark.parametrize("caller", ["main", "subagent"])
def test_retry_stream_disconnect_after_headers_and_partial_output(protocols, monkeypatch, protocol, caller):
    """首字前和半截正文断流都能恢复，最后一次机会成功时不能拼接旧答案。"""
    sent, retries = [], []
    delta, finish = {
        "openai_chat": (
            {"choices": [{"index": 0, "delta": {"content": "ok"}}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        ),
        "openai_responses": (
            {"type": "response.output_text.delta", "delta": "ok"},
            {"type": "response.completed", "response": {"status": "completed"}},
        ),
        "anthropic_messages": (
            {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "ok"}},
            {"type": "message_stop"},
        ),
    }[protocol]

    class Stream(httpx.SyncByteStream):
        def __iter__(self):
            if len(sent) > 1:
                yield f"data: {json.dumps(delta)}\n\n".encode()
            if len(sent) < 6:
                failure = httpx.ReadError if len(sent) % 2 == 0 else httpx.RemoteProtocolError
                raise failure("peer closed connection without sending complete message body (incomplete chunked read)")
            yield f"data: {json.dumps(finish)}\n\n".encode()
            yield b"data: [DONE]\n\n"

    def send(_transport, request):
        sent.append(request)
        return httpx.Response(200, stream=Stream(), headers={"content-type": "text/event-stream"})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    monkeypatch.setattr(time, "sleep", lambda _: None)
    cfg = config(protocol)
    if caller == "main":
        worker = worker_for(cfg)
        worker.retry_status.connect(lambda *args: retries.append(args[1:3]))
        try:
            worker._make_api_call(MESSAGES, use_cache=False)
            assert "".join(worker._response_chunks) == "ok"
            assert retries == [(i, 5) for i in range(1, 6)]
            assert worker._retry_snapshot is None
        finally:
            worker._close_http_client()
    else:
        agent = SubAgentExecutor(
            task_id="s", agent_name="build", task_description="test", llm_config=cfg, agent_manager=None
        )
        agent.retry_status.connect(lambda _, message: retries.append(message))
        try:
            assert agent._make_api_call(MESSAGES)[0] == "ok"
            assert len(retries) == 5 and "5/5" in retries[-1]
        finally:
            if agent._model_channel:
                agent._model_channel.close()
    assert len(sent) == 6


def test_retry_replaces_live_deltas_without_losing_finished_phases(protocols, monkeypatch, qtbot):
    from plugins.qt_frontend.widgets.message_card import MessageCard
    from tests.runtime_probe import model_probe

    worker = model_probe(MESSAGES, [], config("openai_chat"))
    owner = worker._owner
    card = MessageCard("assistant")
    qtbot.addWidget(card)
    card.update_content("已完成")
    card.append_reasoning("上次思考")
    card.finish_output_phase("process")
    owner.content_received.connect(card.update_content, mode="direct")
    owner.reasoning_content_received.connect(card.append_reasoning, mode="direct")
    owner.output_phase_finished.connect(card.finish_output_phase, mode="direct")
    owner.retry_status.connect(card.start_retry_anim, mode="direct")
    owner.retry_resolved.connect(card.stop_retry_anim, mode="direct")
    sent = []
    partial = "旧" * 130  # 足够触发真实 sink 的批量推送

    class Stream(httpx.SyncByteStream):
        def __iter__(self):
            if len(sent) == 1:
                call = {"index": 0, "id": "stale", "function": {"name": "edit", "arguments": "{"}}
                for delta in ({"reasoning_content": "reason" * 10}, {"content": partial}, {"tool_calls": [call]}):
                    event = {"choices": [{"index": 0, "delta": delta}]}
                    yield f"data: {json.dumps(event)}\n\n".encode()
                raise httpx.RemoteProtocolError("incomplete chunked read")
            yield b'data: {"choices":[{"index":0,"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\n'
            yield b"data: [DONE]\n\n"

    def send(_transport, request):
        sent.append(request)
        if len(sent) == 2:
            assert owner.get_interrupted_messages()[-1]["content"] == partial
            assert partial in card._build_incremental_md()
            assert "reason" * 10 in card._build_incremental_md()
        return httpx.Response(200, stream=Stream(), headers={"content-type": "text/event-stream"})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    monkeypatch.setattr(time, "sleep", lambda _: None)
    try:
        worker._make_api_call(MESSAGES, use_cache=False)
        assert len(sent) == 2 and not worker._current_tool_calls
        rendered = card._build_incremental_md()
        assert "上次思考" in rendered and "reason" not in rendered and partial not in rendered
        assert owner.get_interrupted_messages()[-1]["content"] == "ok"
        assert card._stream_text_snapshot() == "已完成ok"
        assert "".join(b["text"] for b in card._content_data if b["type"] == "text") == "已完成ok"
    finally:
        worker._close_http_client()


@pytest.mark.parametrize("failure", [httpx.ReadError, httpx.RemoteProtocolError])
@pytest.mark.parametrize("hold", [False, True])
def test_repeated_empty_disconnect_keeps_last_partial_response(protocols, monkeypatch, failure, hold):
    from tests.runtime_probe import model_probe

    worker = model_probe(MESSAGES, [], config("openai_chat"))
    sent = []

    class Stream(httpx.SyncByteStream):
        def __iter__(self):
            if len(sent) == 1:
                yield b'data: {"choices":[{"index":0,"delta":{"content":"partial"}}]}\n\n'
            raise failure("incomplete chunked read")

    def send(_transport, request):
        sent.append(request)
        return httpx.Response(200, stream=Stream(), headers={"content-type": "text/event-stream"})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    monkeypatch.setattr(time, "sleep", lambda _: None)
    try:
        worker._read_batch = None
        with pytest.raises(failure, match="incomplete chunked read"):
            worker.complete(MESSAGES, hold=hold)
        assert len(sent) == 6
        assert "".join(worker._response_chunks) == "partial"
        assert worker._build_response_message_sequence()[-1]["content"] == "partial"
        saved = worker._owner.get_interrupted_messages()
        assert [msg["content"] for msg in saved] == ([] if hold else ["partial"])
    finally:
        worker._close_http_client()


@pytest.mark.parametrize("protocol", PROTOCOLS)
@pytest.mark.parametrize("stage", ("headers", "stream", "eof"))
def test_no_replay_after_delivery_or_silent_truncation(protocols, monkeypatch, protocol, stage):
    sent = []
    worker = worker_for(config(protocol))
    ui = []
    worker.error_occurred.connect(ui.append)
    data = {
        "openai_chat": {"choices": [{"index": 0, "delta": {"content": "part"}}]},
        "openai_responses": {"type": "response.output_text.delta", "delta": "part"},
        "anthropic_messages": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "part"}},
    }[protocol]

    class Truncated(httpx.SyncByteStream):
        def __iter__(self):
            yield ("data: " + json.dumps(data) + "\n\n").encode()
            if stage == "stream":
                raise httpx.ReadTimeout("read timed out")

    def send(_transport, request):
        sent.append(request)
        if stage == "headers":
            raise httpx.ReadTimeout("read timed out", request=request)
        return httpx.Response(200, stream=Truncated(), headers={"content-type": "text/event-stream"})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    monkeypatch.setattr(time, "sleep", lambda _: None)
    try:
        with pytest.raises((StreamInterruptedError, TimeoutError, openai.APITimeoutError, httpx.ReadTimeout)) as caught:
            worker._make_api_call(MESSAGES, use_cache=False)
        worker._handle_error(caught.value)
        assert "连接中断" in ui[0] if stage == "eof" else "超时" in ui[0]
        assert len(sent) == 1
        assert (
            collect_summary(SummaryRequest(MESSAGES, 128), config(protocol), protocols.resolve(protocol), lambda: False)
            == ""
        )
        assert len(sent) == 2
    finally:
        worker._close_http_client()


@pytest.mark.parametrize(
    ("status", "label", "count"),
    [(401, "认证失败", 1), (429, "速率限制", 6), (503, "服务繁忙", 6), (0, "代理连接失败", 6)],
)
def test_anthropic_error_status_and_backoff(protocols, monkeypatch, status, label, count):
    worker = worker_for(config("anthropic_messages"))
    messages = []
    sent = []
    delays = []
    worker.error_occurred.connect(messages.append)
    worker.retry_status.connect(lambda *args: delays.append(args[-1]))

    def send(_transport, request):
        sent.append(request)
        if not status:
            raise httpx.ProxyError("offline")
        return httpx.Response(status, json={"error": {"message": "failure"}}, headers={"Retry-After": "12"})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    monkeypatch.setattr(time, "sleep", lambda _: None)
    try:
        with pytest.raises((RuntimeError, httpx.ProxyError)) as caught:
            worker._make_api_call(MESSAGES, use_cache=False)
        worker._handle_error(caught.value)
        assert len(sent) == count
        assert messages[0].startswith(f"[{label}]")
        if status == 429:
            assert delays == [12] * (count - 1)
    finally:
        worker._close_http_client()


@pytest.mark.parametrize(
    ("protocol", "code", "detail"),
    [
        ("anthropic_messages", "exceeded_current_quota_error", "You've reached your 5-hour usage limit"),
        (
            "anthropic_messages",
            "rate_limit_error",
            "已达到 Token Plan 用量上限：请升级 Token Plan 套餐或购买积分补充用量。 (2056)",
        ),
        ("anthropic_messages", "rate_limit_error", "已达到Token Plan用量上限"),
        ("openai_chat", "FreeUsageLimitError", "Free usage limit reached. Free models work in OpenCode."),
        ("openai_chat", "FreeUsageLimitError", "请稍后再试。"),
    ],
    ids=["quota-code", "plan-exhausted", "plan-exhausted-compact", "free-exhausted", "free-code"],
)
def test_quota_exhausted_429_fails_fast_with_error_card(protocols, monkeypatch, protocol, code, detail):
    """额度耗尽应一次尝试后立即发 [配额不足]，交给 UI 报错卡片展示。"""
    worker = worker_for(config(protocol))
    messages = []
    sent = []
    delays = []
    worker.error_occurred.connect(messages.append)
    worker.retry_status.connect(lambda *args: delays.append(args))
    quota = {"error": {"type": code, "message": detail}}

    def send(_transport, request):
        sent.append(request)
        return httpx.Response(429, json=quota, headers={"Retry-After": "30"})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    monkeypatch.setattr(time, "sleep", lambda _: None)
    try:
        with pytest.raises(openai.RateLimitError if protocol == "openai_chat" else RuntimeError) as caught:
            worker._make_api_call(MESSAGES, use_cache=False)
        worker._handle_error(caught.value)
        assert len(sent) == 1
        assert delays == []
        assert messages == ["[配额不足] 模型用量已达上限（HTTP 429），请稍后再试或切换模型。"]
    finally:
        worker._close_http_client()


def test_deadline_is_shared_by_fallback_and_retry():
    control = RequestControl(lambda: False, 3, 1)
    with control.activate():
        control.claim()
        assert not control.can_retry(httpx.WriteTimeout("timeout"))
        with pytest.raises(RequestDeadline):
            control.claim()
        control.deadline = time.monotonic() - 0.1
        with pytest.raises(RequestDeadline):
            control.remaining()


@pytest.mark.parametrize("protocol", PROTOCOLS)
@pytest.mark.parametrize("caller", ("worker", "prediction"))
def test_cancel_before_headers_interrupts_socket_without_replay(protocols, monkeypatch, protocol, caller):
    """真实本地连接收完整个 POST 再取消，等待响应头的客户端应先断开。"""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    from types import SimpleNamespace

    from plugins.session_backend.capabilities.ui_core import _model_complete

    closed = threading.Event()
    cancelled = threading.Event()
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.connection.settimeout(4.0)
            calls.append(self.rfile.read(int(self.headers["Content-Length"])))
            if caller == "prediction":
                cancelled.set()
            else:
                worker.cancel()
            try:
                if not self.rfile.read(1):
                    closed.set()
            except ConnectionResetError:
                closed.set()

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        cfg = config(protocol)
        cfg["API_URL"] = f"http://127.0.0.1:{server.server_port}/v1"
        worker = worker_for(cfg)
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            if caller == "prediction":
                host = SimpleNamespace(_get_current_model_config=lambda: cfg)
                complete = _model_complete(host)
                assert complete("预测", history=MESSAGES, cancelled=cancelled.is_set, timeout=5) == ""
                assert complete("已取消", cancelled=cancelled.is_set) == ""
            else:
                assert worker._make_api_call(MESSAGES, use_cache=False) == (None, None)
            assert closed.wait(1.0)
            assert len(calls) == 1
        finally:
            worker._close_http_client()
            server.shutdown()
            thread.join(1.0)


def test_anthropic_auth_refresh_and_cache_fallback_share_cap(protocols, monkeypatch):
    cfg = config("anthropic_messages")
    worker = worker_for(cfg)
    sent = []
    monkeypatch.setattr(time, "sleep", lambda _: None)
    statuses = iter([401, 400, 503, 503, 503, 503])

    def send(_transport, request):
        sent.append((request.headers.get_list("authorization"), request.read()))
        return httpx.Response(next(statuses), text="cache_control unsupported")

    def refresh():
        worker.llm_config["API_KEY"] = "refreshed"
        return True

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    monkeypatch.setattr(worker, "_retry_after_auth_error", refresh)
    try:
        with pytest.raises(RuntimeError, match="503"):
            worker._make_api_call(MESSAGES, use_cache=False)
        assert [headers for headers, _ in sent] == [["Bearer unused"]] + [["Bearer refreshed"]] * 5
        assert [b"cache_control" in body for _, body in sent] == [True, True] + [False] * 4
    finally:
        worker._close_http_client()


def test_cancelled_before_cache_fallback_does_not_send_twice(protocols, monkeypatch):
    worker = worker_for(config("anthropic_messages"))
    sent = []

    def send(_transport, request):
        sent.append(request)
        worker.cancel()
        return httpx.Response(400, text="cache_control unsupported")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    try:
        assert worker._make_api_call(MESSAGES, use_cache=False) == (None, None)
        assert len(sent) == 1
    finally:
        worker._close_http_client()


@pytest.mark.parametrize("failure", ("write", "503"))
def test_cache_fallback_is_kept_on_transport_retry(protocols, monkeypatch, failure):
    sent = []

    def send(_transport, request):
        sent.append(request.read())
        if len(sent) == 1:
            return httpx.Response(400, text="cache_control unsupported")
        if len(sent) == 2:
            if failure == "write":
                raise httpx.WriteTimeout("timeout", request=request)
            return httpx.Response(503, text="busy")
        return httpx.Response(
            200,
            text=(
                'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"ok"}}\n\n'
                'data: {"type":"message_stop"}\n\n'
            ),
        )

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    monkeypatch.setattr(time, "sleep", lambda _: None)
    protocol = "anthropic_messages"
    assert (
        collect_summary(SummaryRequest(MESSAGES, 128), config(protocol), protocols.resolve(protocol), lambda: False)
        == "ok"
    )
    assert [b"cache_control" in body for body in sent] == [True, False, False]


@pytest.mark.parametrize("exc", [UploadTimeout("请求体 413.0 KiB"), httpx.WriteTimeout(""), httpx.ReadTimeout("")])
def test_timeout_classification_ignores_request_size(exc):
    from plugins.model_backend.inference.error_handler.error_classifier import FailoverReason, get_error_classifier

    result = get_error_classifier().classify(exc)
    assert result.reason == FailoverReason.timeout
    assert result.status_code is None
    assert not result.should_compress


def test_truncated_error_body_retains_status_and_delay(protocols, monkeypatch):
    from plugins.model_backend.inference.error_handler.error_classifier import FailoverReason, get_error_classifier
    from plugins.model_backend.inference.error_handler.retry_helper import get_retry_delay
    from plugins.model_backend.contracts.request_control import TransportHTTPError

    class Truncated(httpx.SyncByteStream):
        def __iter__(self):
            yield b'{"error":'
            raise httpx.ReadTimeout("timeout")

    def send(_transport, request):
        return httpx.Response(429, stream=Truncated(), headers={"retry-after": "9"})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    with pytest.raises(TransportHTTPError) as caught:
        protocols.resolve("anthropic_messages").create_stream(config("anthropic_messages"), MESSAGES)
    result = get_error_classifier().classify(caught.value)
    assert result.reason == FailoverReason.rate_limit
    assert get_retry_delay(caught.value, 0) == 9


@pytest.mark.parametrize("finish", [None, "length", "content_filter", "stop"])
@pytest.mark.parametrize("caller", ["approval", "plugin"])
def test_background_text_must_finish_before_return(monkeypatch, caller, finish):
    from types import SimpleNamespace
    from plugins.approval_backend.interaction.approval_review import ApprovalReviewTask
    from plugins.session_backend.capabilities.ui_core import _model_complete

    cfg = config("openai_chat")
    decision = {"decision": "allow", "reason": "ok"}
    content = json.dumps(decision)
    sent = []

    def send(_transport, request):
        sent.append(request)
        choice = {"index": 0, "delta": {"content": content}, "finish_reason": finish}
        data = "data: " + json.dumps({"choices": [choice]}) + "\n\n"
        if finish:
            data += 'data: {"choices":[]}\n\ndata: [DONE]\n\n'
        return httpx.Response(200, text=data, headers={"content-type": "text/event-stream"})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    if caller == "approval":
        results = []
        task = ApprovalReviewTask(
            "read", {}, "", cfg, lambda result, error=None: results.append((result, error)), timeout=3
        )
        task.run()
        assert len(results) == 1
        result, error = results[0]
        if finish == "stop":
            assert result == decision and error is None
        else:
            assert result is None and error
    else:
        host = SimpleNamespace(_get_current_model_config=lambda: cfg)
        value = _model_complete(host)("test", timeout=3)
        assert value == (content if finish == "stop" else "")
    assert len(sent) == 1
    assert max(sent[0].extensions["timeout"].values()) <= 3.0


def test_transport_reload_with_previous_sdk_exports(monkeypatch):
    """运行中的宿主不会随传输插件一起重载 SDK 和事件契约。"""
    import runpy
    from pathlib import Path

    from drifox_zero import sdk
    from plugins.model_backend.contracts import stream_sink

    monkeypatch.delitem(vars(sdk), "build_model_http_client", raising=False)
    monkeypatch.delitem(sdk._SYMBOLS, "build_model_http_client", raising=False)
    monkeypatch.delitem(vars(stream_sink), "require_stream_finish", raising=False)
    registry = TransportRegistry()
    directory = Path(__file__).resolve().parents[2] / "plugins" / "system-transports" / "transports"
    for protocol in PROTOCOLS:
        module = runpy.run_path(str(directory / (protocol + ".py")))
        module["register"]({"model.transport.register": registry.register})
        assert registry.resolve(protocol).id == protocol


@pytest.mark.parametrize("protocol", PROTOCOLS)
def test_plugin_preview_uses_one_request_without_reasoning_content(protocols, monkeypatch, protocol):
    from plugins.model_backend.inference.completion import completion_for

    frames = {
        "openai_chat": [
            {"choices": [{"index": 0, "delta": {"reasoning_content": "内部过程"}}]},
            {"choices": [{"index": 0, "delta": {"content": "正文"}}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        ],
        "anthropic_messages": [
            {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "内部过程"}},
            {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "正文"}},
            {"type": "message_delta", "delta": {"stop_reason": "end_turn"}},
            {"type": "message_stop"},
        ],
        "openai_responses": [
            {"type": "response.output_text.delta", "delta": "正文"},
            {"type": "response.completed", "response": {"status": "completed"}},
        ],
    }[protocol]
    calls, events = [], []
    cfg = config(protocol)

    def send(_transport, request):
        calls.append(request)
        sse = "".join("data: " + json.dumps(row) + "\n\n" for row in frames)
        return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})

    def receive(event):
        events.append(event)
        if "delta" in event:
            raise RuntimeError("预览窗口已关闭")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    complete = completion_for(lambda *_: (cfg, "session"))
    assert complete("核对", on_progress=receive, retry_transient=True) == "正文"
    assert len(calls) == 1
    assert "思考模式" not in cfg
    # 轻量补全关闭思考，Messages 在传输层已忽略 thinking_delta。
    expected = [{"phase": "reasoning"}] if protocol == "openai_chat" else []
    assert events == expected + [{"delta": "正文"}]


@pytest.mark.parametrize("failure", ["billing", "output_limit", "configuration"])
def test_plugin_error_reports_only_a_category(protocols, monkeypatch, failure):
    from plugins.model_backend.inference.completion import completion_for

    events = []

    def send(_transport, request):
        if failure == "billing":
            return httpx.Response(402, json={"error": {"message": "服务商原文"}})
        sse = 'data: {"choices":[{"index":0,"delta":{"content":"截断"},"finish_reason":"length"}]}\n\n'
        return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    cfg = {} if failure == "configuration" else config("openai_chat")
    complete = completion_for(lambda *_: (cfg, "session"))
    assert complete("核对", on_progress=events.append) == ""
    assert events[-1] == {"error": failure}


def test_plugin_preview_resets_only_after_interrupted_stream(protocols, monkeypatch):
    from plugins.model_backend.inference.completion import completion_for

    calls, events = [], []

    class Broken(httpx.SyncByteStream):
        def __iter__(self):
            yield b'data: {"choices":[{"index":0,"delta":{"content":"first"}}]}\n\n'
            raise httpx.RemoteProtocolError("incomplete chunked read")

    def send(_transport, request):
        calls.append(request)
        headers = {"content-type": "text/event-stream"}
        if len(calls) == 1:
            return httpx.Response(200, stream=Broken(), headers=headers)
        sse = 'data: {"choices":[{"index":0,"delta":{"content":"next"},"finish_reason":"stop"}]}\n\n'
        return httpx.Response(200, text=sse, headers=headers)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    monkeypatch.setattr(time, "sleep", lambda _: None)
    complete = completion_for(lambda *_: (config("openai_chat"), "s"))
    assert complete("核对", on_progress=events.append, retry_transient=True) == "next"
    assert events == [{"delta": "first"}, {"reset": True}, {"delta": "next"}]
    assert len(calls) == 2


def test_follow_up_uses_native_messages_with_session_auth(protocols, monkeypatch):
    """主对话走 Messages 时，追问也必须使用同一协议、会话头和服务商动态鉴权。"""
    from types import SimpleNamespace

    from plugins.session_backend.capabilities.ui_core import _model_complete

    cfg = {
        "模型名称": "k3.2-flash",
        "API_URL": "https://example.invalid/coding/v1",
        "认证方式": "anthropic",
        "API_KEY": "unused",
        "思考模式": True,
        "思考等级": "max",
    }
    sent = []

    def send(_transport, request):
        sent.append(request)
        if request.url.path != "/coding/v1/messages":
            return httpx.Response(401, json={"error": {"message": "Invalid Authentication"}})
        data = (
            'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"展开说说第二点"}}\n\n'
            'data: {"type":"message_delta","delta":{"stop_reason":"end_turn"}}\n\n'
            'data: {"type":"message_stop"}\n\n'
        )
        return httpx.Response(200, text=data, headers={"content-type": "text/event-stream"})

    def headers(config, sid):
        return {"Authorization": "Bearer test-access", "x-api-key": "test-access", "x-session": sid}

    monkeypatch.setattr("plugins.model_backend.core.modelmeta.provider_profile.resolve_extra_headers", headers)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    host = SimpleNamespace(_get_current_model_config=lambda: cfg)
    out = _model_complete(host)("对话", system="下一句", max_tokens=256, temperature=0.2, session_id="s", timeout=5)
    assert [r.url.path for r in sent] == ["/coding/v1/messages"]
    assert out == "展开说说第二点"
    request = sent[0]
    body = json.loads(request.content)
    assert body["model"] == "k3.2-flash" and body["max_tokens"] == 256 and body["temperature"] == 0.2
    assert "thinking" not in body and "tools" not in body and cfg["思考模式"] is True
    assert request.headers["authorization"] == "Bearer test-access"
    assert request.headers["x-api-key"] == "test-access" and request.headers["x-session"] == "s"
    assert max(request.extensions["timeout"].values()) <= 5


def test_follow_up_explicit_responses_model_uses_its_own_endpoint(protocols, monkeypatch):
    from types import SimpleNamespace

    from plugins.session_backend.capabilities.ui_core import _model_complete

    requests = []

    def send(_transport, request):
        requests.append(request)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=(
                b'event: response.output_text.delta\ndata: {"type":"response.output_text.delta","delta":"Compare both"}\n\n'
                b'event: response.completed\ndata: {"type":"response.completed","response":{"status":"completed"}}\n\n'
                b'data: [DONE]\n\n'
            ),
        )

    def resolve(query, **options):
        assert query == "independent:mini"
        return {**config("openai_responses"), "模型名称": "mini", "API_URL": "https://independent.invalid/v1"}

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    host = SimpleNamespace(_resolve_model_config_by_query=resolve)
    result = _model_complete(host)("next?", model_query="independent:mini", max_tokens=256)
    assert result == "Compare both"
    assert [str(r.url) for r in requests] == ["https://independent.invalid/v1/responses"]
    assert json.loads(requests[0].content)["max_output_tokens"] == 256


@pytest.mark.parametrize("protocol", PROTOCOLS)
@pytest.mark.parametrize("failure", ("connect", "auth"))
def test_prediction_retries_only_transient_connection_errors(protocols, monkeypatch, protocol, failure):
    from types import SimpleNamespace

    from plugins.session_backend.capabilities.ui_core import _model_complete

    requests = []

    def send(_transport, request):
        requests.append(request)
        if failure == "connect":
            raise httpx.ConnectError("SSL: UNEXPECTED_EOF_WHILE_READING", request=request)
        return httpx.Response(401, json={"error": {"message": "Invalid Authentication"}})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    monkeypatch.setattr(time, "sleep", lambda _: None)
    host = SimpleNamespace(_get_current_model_config=lambda: config(protocol))
    assert _model_complete(host)("next?", retry_transient=True, timeout=6) == ""
    assert len(requests) == (2 if failure == "connect" else 1)


@pytest.mark.parametrize("caller", ["main", "subagent"])
@pytest.mark.parametrize("protocol", ["openai_chat", "anthropic_messages"])
def test_proxy_switch_during_backoff_routes_next_post_to_new_proxy(protocols, monkeypatch, protocol, caller):
    """两个回环 HTTP 代理。旧代理断连，切换后新代理直接返回完整 SSE，不访问外网。"""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    cfg = config(protocol)
    cfg["API_URL"] = "http://model.invalid/v1"
    visits = []
    data = {
        "openai_chat": (
            'data: {"choices":[{"index":0,"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
        ),
        "anthropic_messages": (
            'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"ok"}}\n\n'
            'data: {"type":"message_stop"}\n\n'
        ),
    }[protocol].encode()

    class Proxy(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            visits.append((self.server.server_port, self.path))
            if self.server is old:
                self.close_connection = True
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    def switch_proxy(*args):
        monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{new.server_port}")

    with ThreadingHTTPServer(("127.0.0.1", 0), Proxy) as old, ThreadingHTTPServer(("127.0.0.1", 0), Proxy) as new:
        for name in ("NO_PROXY", "no_proxy", "HTTP_PROXY", "ALL_PROXY", "all_proxy"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{old.server_port}")
        monkeypatch.setattr(time, "sleep", lambda _: None)
        worker = (
            worker_for(cfg)
            if caller == "main"
            else SubAgentExecutor(
                task_id="s", agent_name="build", task_description="test", llm_config=cfg, agent_manager=None
            )
        )
        worker.retry_status.connect(switch_proxy)
        for server in (old, new):
            threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        try:
            if caller == "main":
                worker._make_api_call(MESSAGES, use_cache=False)
                assert "".join(worker._response_chunks) == "ok"
            else:
                assert worker._make_api_call(MESSAGES)[0] == "ok"
            assert [port for port, _ in visits] == [old.server_port, new.server_port]
            assert all(path.startswith(cfg["API_URL"]) for _, path in visits)
        finally:
            old.shutdown()
            new.shutdown()
            if caller == "main":
                worker._close_http_client()
            elif worker._model_channel:
                worker._model_channel.close()


@pytest.mark.parametrize("protocol", PROTOCOLS)
def test_network_retry_rebuilds_pool_even_when_proxy_port_unchanged(protocols, monkeypatch, protocol):
    worker = worker_for(config(protocol))
    attempts = []

    def send(transport, request):
        attempts.append((transport, request.extensions["timeout"].copy()))
        raise httpx.ConnectTimeout("TLS handshake timeout", request=request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    monkeypatch.setattr(time, "sleep", lambda _: None)
    try:
        with pytest.raises((httpx.ConnectTimeout, openai.APITimeoutError)):
            worker._make_api_call(MESSAGES, use_cache=False)
        assert len(attempts) == 6
        assert len({transport for transport, _ in attempts}) == len(attempts)
        first, *reconnects = (limits for _, limits in attempts)
        assert all(first["connect"] > limits["connect"] == 10 for limits in reconnects)
        assert all(first["read"] == limits["read"] for limits in reconnects)
    finally:
        worker._close_http_client()


@pytest.mark.parametrize("protocol", PROTOCOLS)
def test_proxy_503_is_not_a_model_service_error(protocols, monkeypatch, protocol):
    worker = worker_for(config(protocol))
    retries, errors = [], []
    worker.retry_status.connect(lambda *args: retries.append(args[:3]))
    worker.error_occurred.connect(errors.append)

    def send(_transport, request):
        raise httpx.ProxyError("503 Service Unavailable", request=request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    monkeypatch.setattr(time, "sleep", lambda _: None)
    try:
        with pytest.raises((httpx.ProxyError, openai.APIConnectionError)) as caught:
            worker._make_api_call(MESSAGES, use_cache=False)
        worker._handle_error(caught.value)
        assert retries == [("代理连接失败（503）", i, 5) for i in range(1, 6)]
        assert len(errors) == 1 and errors[0].startswith("[代理连接失败（503）]")
        assert worker._retry_snapshot is None
    finally:
        worker._close_http_client()


@pytest.mark.parametrize("native", [False, True])
def test_proxy_change_between_tool_turns_replaces_healthy_pool(qapp, monkeypatch, native):
    worker = worker_for(config("anthropic_messages" if native else "openai_chat"))
    monkeypatch.setenv("https_proxy", "http://127.0.0.1:10101")
    try:
        old = worker._get_http_client(native=native)
        assert worker._get_http_client(native=native) is old
        monkeypatch.setenv("https_proxy", "http://127.0.0.1:10102")
        new = worker._get_http_client(native=native)
        assert old is not new
        assert old.is_closed if native else old.is_closed()
        assert worker._get_http_client(native=native) is new
    finally:
        worker._close_http_client()


def test_chat_done_drains_http_tail_for_connection_reuse(protocols, monkeypatch):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    sockets = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            sockets.append(self.connection)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            chunk = b'data: {"choices":[{"index":0,"delta":{"content":"OK"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
            self.wfile.write(b"%x\r\n" % len(chunk) + chunk + b"\r\n0\r\n\r\n")

    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        cfg = config("openai_chat")
        cfg["API_URL"] = f"http://127.0.0.1:{server.server_port}/v1"
        worker = worker_for(cfg)
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            for _ in range(2):
                worker._clear_pending_response_state()
                worker._make_api_call(MESSAGES, use_cache=False)
                assert list(worker._response_chunks) == ["OK"]
            assert len(sockets) == 2 and sockets[0] is sockets[1]
            assert "tcp_start_ms" not in worker._last_transport_metrics
        finally:
            worker._close_http_client()
            server.shutdown()
            thread.join(1)
