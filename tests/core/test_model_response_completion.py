"""通过内存 HTTP 响应验证真实 SDK、传输器和接收器。"""

import json
from importlib import import_module

import httpx
import pytest
from tests.core.test_turn_transport import worker as worker
from plugins.model_backend.contracts.stream_sink import StreamInterruptedError


@pytest.mark.parametrize("streaming", [True, False])
@pytest.mark.parametrize("reason", ["stop", "length", "content_filter", "no_usage"])
def test_finish_and_usage(worker, monkeypatch, streaming, reason):
    model = "gpt-4o" if streaming else "o3-mini"
    worker.llm_config.update(
        {
            "协议入口": "transport:openai_chat",
            "模型名称": model,
            "API_URL": "https://example.invalid/v1",
        }
    )
    calls = []

    def handle(_, request):
        body = json.loads(request.read())
        calls.append(body["stream"])
        assert body["stream"] is streaming
        field = "delta" if streaming else "message"
        data = {
            "id": "test",
            "model": model,
            "created": 123,
            "object": "chat.completion.chunk" if streaming else "chat.completion",
            "choices": [
                {
                    "index": 0,
                    field: {"role": "assistant", "content": "partial"},
                    "finish_reason": "stop" if reason == "no_usage" else reason,
                }
            ],
            "usage": {
                "prompt_tokens": 100,
                "completion_tokens": 20,
                "total_tokens": 120,
                "prompt_tokens_details": {"cached_tokens": 80},
            },
        }
        if reason == "no_usage":
            data.pop("usage")
        if streaming:
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=("data: " + json.dumps(data) + "\n\ndata: [DONE]\n\n").encode(),
            )
        return httpx.Response(200, json=data)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)

    def send():
        return worker._make_api_call([{"role": "user", "content": "test"}], use_cache=False)

    if reason == "no_usage":
        assert send() == (False, False)
        assert not worker._last_usage
        assert worker._cache_tracker.get_session_stats().requests == 0
        return
    if reason == "stop":
        result = send()
        assert result == (False, False)
        assert worker._last_usage and worker._last_usage["total_tokens"] == 120, worker._last_usage
        assert worker._cache_tracker.get_last_stats().cache_read_tokens == 80
    else:
        with pytest.raises(StreamInterruptedError, match=reason):
            send()
    assert calls == [streaming]
    # 流式响应在结束时汇总，非流式直接记账。两种路径都只应结算一次。
    stats = worker._cache_tracker.get_session_stats()
    assert (stats.requests, stats.prompt_tokens, stats.completion_tokens, stats.cache_read_tokens) == (1, 100, 20, 80)
    assert "".join(worker._response_chunks) == "partial"


@pytest.mark.parametrize("delta", ["", "前", "前后"])
def test_responses_final_text(worker, monkeypatch, delta):
    worker._turn_transport.settings["responses_websocket"] = False
    worker.llm_config.update(
        {
            "协议入口": "transport:openai_responses",
            "API_URL": "https://example.invalid/v1",
        }
    )
    item = {
        "type": "message",
        "id": "m1",
        "role": "assistant",
        "status": "completed",
        "content": [{"type": "output_text", "text": "前后", "annotations": []}],
    }
    pos = dict(item_id="m1", output_index=0, content_index=0)
    events = [
        {
            "type": "response.output_item.added",
            "item": dict(item, content=[], status="in_progress"),
            "output_index": 0,
        }
    ]
    if delta:
        events.append({"type": "response.output_text.delta", "delta": delta, **pos})
    events.extend(
        [
            {"type": "response.output_text.done", "text": "前后", **pos},
            {"type": "response.output_item.done", "item": item, "output_index": 0},
            {
                "type": "response.completed",
                "response": {"id": "r1", "status": "completed", "output": [item]},
            },
        ]
    )

    def handle(_, request):
        body = "".join("data: " + json.dumps(event) + "\n\n" for event in events)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body.encode())

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    result = worker._make_api_call([{"role": "user", "content": "test"}], use_cache=False)
    assert result == (False, False)
    assert "".join(worker._response_chunks) == "前后"


def _content(events):
    transport = import_module("plugins.system-transports.transports.openai_responses").OpenAIResponsesTransport()
    return "".join(event.text for event in transport.to_events(events) if event.type == "content_delta")


def _message(item_id, *texts):
    return {"type": "message", "id": item_id, "content": [{"type": "output_text", "text": t} for t in texts]}


def test_final_snapshot_without_delta():
    output = [_message("a", "甲", "乙"), _message("b", "丙")]
    assert _content([{"type": "response.completed", "response": {"output": output}}]) == "甲乙丙"


@pytest.mark.parametrize("position", [{}, {"output_index": 0}, {"item_id": "a"}])
def test_mixed_output_identifiers_and_multiple_parts(position):
    events = [
        {"type": "response.output_text.delta", "delta": "甲", **position},
        {
            "type": "response.content_part.done",
            "part": {"type": "output_text", "text": "甲乙"},
            "item_id": "a",
            "output_index": 0,
        },
        {"type": "response.output_text.done", "item_id": "a", "content_index": 1, "text": "丙"},
        {"type": "response.output_text.delta", "item_id": "b", "delta": "丁"},
        {"type": "response.completed", "response": {"output": [_message("a", "甲乙", "丙"), _message("b", "丁戊")]}},
    ]
    assert _content(events) == "甲乙丙丁戊"


@pytest.mark.parametrize("out_of_order", [False, True])
def test_never_append_conflicting_or_misplaced_suffix(out_of_order):
    events = [{"type": "response.output_text.delta", "item_id": "a", "delta": "甲"}]
    if out_of_order:
        events.append({"type": "response.output_text.delta", "item_id": "b", "delta": "乙"})
    events.append({"type": "response.output_text.done", "item_id": "a", "text": "甲丙" if out_of_order else "丙"})
    with pytest.raises(StreamInterruptedError, match="顺序" if out_of_order else "不一致"):
        _content(events)
