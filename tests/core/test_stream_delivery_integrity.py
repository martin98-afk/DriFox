"""离线回归用例。仅使用本地回环与拦截的 HTTP 请求。"""

import json
import threading

import httpx
import pytest

from plugins.model_backend.contracts.stream_sink import StreamInterruptedError
from plugins.model_backend.inference import response_socket
from plugins.session_backend.core.conversation.service import ConversationService
from plugins.session_events import events as ev
from tests.core.test_backend_session_runner import _make_backend
from tests.core.test_turn_transport import CALL, USER
from tests.core.test_turn_transport import socket_peer as socket_peer
from tests.core.test_turn_transport import worker as worker


def test_parameters(worker, socket_peer):
    """复用仓库回环服务器，工具参数仅在 output_item.done 中完整出现。"""
    worker._make_api_call([USER], use_cache=False)
    assert json.loads(worker._current_tool_calls["c1"]["function"]["arguments"]) == json.loads(CALL["arguments"])


def sse(*events):
    data = "".join("data: " + json.dumps(e) + "\n\n" for e in events)
    return httpx.Response(200, content=data.encode(), headers={"content-type": "text/event-stream"})


@pytest.mark.parametrize("delta", ["", '{"path":', '{"path":"x"}'])
def test_sse_parameters(worker, monkeypatch, delta):
    worker._turn_transport.settings["responses_websocket"] = False
    item = dict(CALL, id="fc1", status="completed")
    events = [{"type": "response.output_item.added", "item": dict(item, arguments=""), "output_index": 0}]
    if delta:
        events.append({"type": "response.function_call_arguments.delta", "item_id": "fc1", "delta": delta})
    events.append({"type": "response.output_item.done", "item": item, "output_index": 0})
    events.append({"type": "response.completed", "response": {"output": [item]}})
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda *args: sse(*events))
    worker._make_api_call([USER], use_cache=False)
    assert worker._current_tool_calls["c1"]["function"]["arguments"] == CALL["arguments"]


@pytest.mark.parametrize("source", ["item", "arguments", "completed"])
def test_interleaved_arguments(worker, monkeypatch, source):
    worker._turn_transport.settings["responses_websocket"] = False
    items = [dict(CALL, id="fc1"), dict(CALL, id="fc2", call_id="c2", arguments='{"path":"y"}')]
    events = [
        {"type": "response.output_item.added", "item": dict(item, arguments=""), "output_index": i}
        for i, item in enumerate(items)
    ]
    for item in items:
        events.append({"type": "response.function_call_arguments.delta", "item_id": item["id"], "delta": '{"path":'})
    for item in reversed(items):
        if source == "item":
            events.append({"type": "response.output_item.done", "item": item})
        elif source == "arguments":
            events.append(
                {
                    "type": "response.function_call_arguments.done",
                    "item_id": item["id"],
                    "arguments": item["arguments"],
                }
            )
    output = items if source == "completed" else []
    events.append({"type": "response.completed", "response": {"output": output}})
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda *args: sse(*events))
    worker._make_api_call([USER], use_cache=False)
    assert list(worker._current_tool_calls) == ["c1", "c2"]
    for item in items:
        assert worker._current_tool_calls[item["call_id"]]["function"]["arguments"] == item["arguments"]


@pytest.mark.parametrize("protocol", ["openai_responses", "openai_chat", "anthropic_messages"])
def test_empty_stream(worker, monkeypatch, protocol):
    worker.llm_config.update({"协议入口": "transport:" + protocol, "API_URL": "https://example.invalid/v1"})
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda *args: sse())
    with pytest.raises(StreamInterruptedError):
        worker._make_api_call([{"role": "user", "content": "hello"}], use_cache=False)


@pytest.mark.parametrize("ws,case", [(False, "file"), (True, "file"), (True, "other"), (True, "late")])
def test_file_fallback(worker, monkeypatch, ws, case):
    worker.llm_config.update({"API_URL": "https://api.openai.com/v1", "声明_支持图像": True})
    worker._turn_transport.settings.update(image_files=True, responses_websocket=ws)
    requests = []
    error = {"type": "error", "status": 400, "error": {"code": "invalid_file", "message": "invalid file_id"}}
    success = [{"type": "response.output_text.delta", "delta": "ok"}, {"type": "response.completed", "response": {}}]

    if case == "other":
        error["error"] = {"code": "invalid_request", "message": "invalid model"}
    rejected = [success[0], error] if case == "late" else [error]

    class Peer:
        socket = close_code = None

        def send(self, data, **kw):
            requests.append(json.loads(data))
            self.events = iter(rejected if b"file_id" in data else success)

        def recv(self, **kw):
            return json.dumps(next(self.events)).encode()

        def close(self):
            pass

    def send(transport, request):
        if request.url.path.endswith("/files"):
            return httpx.Response(200, json={"id": "file-1"})
        data = request.read()
        requests.append(json.loads(data))
        if b"file_id" in data:
            return httpx.Response(400, json=error)
        return sse(*success)

    monkeypatch.setattr(response_socket, "_connect", lambda *args: Peer())
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    if case != "file":
        with pytest.raises(StreamInterruptedError):
            worker._make_api_call([USER], use_cache=False)
        assert len(requests) == 1
        assert not worker._turn_transport.files_disabled
        return
    worker._make_api_call([USER], use_cache=False)
    assert len(requests) == 2 and "file_id" in str(requests[0]) and "image_url" in str(requests[1])


@pytest.mark.parametrize("event", [ev.STREAM_CHUNK, ev.QUESTION_REQUESTED, ev.RUN_FINISHED])
def test_late_event(event):
    service = ConversationService(dispatcher=lambda *_: None)
    sid = "audit"
    old = service.send(sid, "first")
    service.stop(sid)
    new = service.send(sid, "second")
    try:
        before = service.frontend_snapshot(sid)
        service.publish(sid, event, {"request_id": old, "text": "old response", "call_id": "old call"})
        after = service.frontend_snapshot(sid)
        assert after["seq"] == before["seq"]
        assert after["request_id"] == new
        assert after["stream"] == before["stream"]
        assert after["pending"] == before["pending"]
    finally:
        service.forget_session(sid)


def test_concurrent_subscribers_receive_monotonic_sequences():
    service = ConversationService(dispatcher=lambda *_: None)
    entered, release = threading.Event(), threading.Event()
    seen = []

    def pause(sid, event):
        if event["seq"] == 1:
            entered.set()
            release.wait(5)

    service.subscribe("s", pause)
    service.subscribe("s", lambda sid, event: seen.append(event["seq"]))
    first = threading.Thread(target=service.publish, args=("s", ev.MESSAGES_UPDATED))
    first.start()
    try:
        assert entered.wait(2)
        service.publish("s", ev.MESSAGES_UPDATED)
        assert not seen
    finally:
        release.set()
        first.join(3)
    assert seen == [1, 2]


def test_unsubscribe_during_delivery_and_failing_subscriber():
    service = ConversationService(dispatcher=lambda *_: None)
    all_events, detached = [], []

    def cancel(sid, event):
        if event["type"] == ev.RUN_STARTED:
            service.stop(sid)
            subscription.unsubscribe()
            raise ValueError("observer failed")

    service.subscribe("s", cancel)
    subscription = service.subscribe("s", lambda sid, event: detached.append(event["seq"]))
    service.subscribe("s", lambda sid, event: all_events.append(event["seq"]))
    service.send("s", "hello")
    service.publish("s", ev.MESSAGES_UPDATED)
    assert detached == []
    assert all_events == [1, 2, 3]


def test_stop_order():
    service = ConversationService(dispatcher=lambda *_: None)
    seen = []

    def stop(sid, event):
        if event["type"] == ev.RUN_STARTED:
            service.stop(sid)

    service.subscribe("s", stop)
    service.subscribe("s", lambda sid, event: seen.append((event["seq"], event["type"])))
    service.send("s", "hello")
    assert seen == [(1, ev.RUN_STARTED), (2, ev.RUN_STOPPED)]


@pytest.mark.usefixtures("isolated_conversation_service")
def test_previous_callback(qapp):
    """回放直接到达后端的旧回调，故意绕过默认 UIEngine 的上游过滤。"""
    backend, service, a, b, engines = _make_backend()
    sid = a.session_id
    try:
        first = backend.send_to_session(sid, "first", session=a)
        previous = dict(engines[sid].callbacks)
        service.stop(sid)
        second = backend.send_to_session(sid, "second", session=a)
        assert first != second and service.snapshot(sid)["request_id"] == second
        previous["content_received"]("late text from first")
        previous["question_asked"]({"question": "late question"})
        previous["stream_finished"]("late answer")
        state = service.frontend_snapshot(sid)
        assert state["request_id"] == second
        assert not state["stream"] and not state["pending"]
        assert not a.messages
        engines[sid].emit("content_received", "current")
        assert service.frontend_snapshot(sid)["stream"]["text"] == "current"
    finally:
        backend.cleanup()
