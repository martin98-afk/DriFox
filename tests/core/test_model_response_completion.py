"""通过内存 HTTP 响应验证真实 SDK、传输器和接收器。"""

import json

import httpx
import pytest
from tests.core.test_turn_transport import worker as worker
from plugins.model_backend.contracts.stream_sink import StreamInterruptedError


@pytest.mark.parametrize("streaming", [True, False])
@pytest.mark.parametrize("reason", ["stop", "length", "content_filter"])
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
                    "finish_reason": reason,
                }
            ],
            "usage": {
                "prompt_tokens": 100,
                "completion_tokens": 20,
                "total_tokens": 120,
                "prompt_tokens_details": {"cached_tokens": 80},
            },
        }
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

    if reason == "stop":
        result = send()
        assert calls == [streaming] and result == (False, False)
        assert worker._last_usage and worker._last_usage["total_tokens"] == 120, worker._last_usage
        assert worker._cache_tracker.get_last_stats().cache_read_tokens == 80
    else:
        with pytest.raises(StreamInterruptedError):
            send()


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
