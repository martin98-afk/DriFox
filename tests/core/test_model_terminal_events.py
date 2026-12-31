"""用本地构造的 HTTP 响应覆盖模型拒答、取消以及内容过滤。"""

import json

import httpx
import pytest

from plugins.model_backend.contracts.stream_sink import StreamInterruptedError
from tests.core.test_turn_transport import worker as worker


def _send(worker, monkeypatch, events, model="gpt-4o", protocol="openai_responses"):
    worker._turn_transport.settings["responses_websocket"] = False
    worker.llm_config.update({"协议入口": "transport:" + protocol, "模型名称": model, "API_URL": "https://example.invalid/v1"})

    def handle(_, request):
        if not json.loads(request.read())["stream"]:
            return httpx.Response(200, json=events[0])
        body = "".join("data: " + json.dumps(event) + "\n\n" for event in events)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body.encode())

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    return worker._make_api_call([{"role": "user", "content": "问题"}], use_cache=False)


@pytest.mark.parametrize("stream", [True, False])
def test_chat_refusal_text_is_not_empty(worker, monkeypatch, stream):
    model = "gpt-4o" if stream else "o3-mini"
    field = "delta" if stream else "message"
    event = {
        "id": "test", "model": model, "created": 123,
        "object": "chat.completion.chunk" if stream else "chat.completion",
        "choices": [{"index": 0, field: {"role": "assistant", "content": None, "refusal": "无法回答"}, "finish_reason": "stop"}],
    }
    assert _send(worker, monkeypatch, [event], model, "openai_chat") == (False, False)
    assert "".join(worker._response_chunks) == "无法回答"


@pytest.mark.parametrize("stage", ["delta", "done", "part", "item", "final"])
def test_responses_refusal_is_shown_once(worker, monkeypatch, stage):
    pos = dict(item_id="msg", output_index=0, content_index=0)
    part = {"type": "refusal", "refusal": "无法回答"}
    item = {"type": "message", "id": "msg", "role": "assistant", "status": "completed", "content": [part]}
    events = [
        {"type": "response.refusal.delta", "delta": "无法", **pos},
        {"type": "response.refusal.done", "refusal": "无法回答", **pos},
        {"type": "response.content_part.done", "part": part, **pos},
        {"type": "response.output_item.done", "item": item, "output_index": 0},
        {"type": "response.completed", "response": {"id": "r", "status": "completed", "output": [item]}},
    ]
    assert _send(worker, monkeypatch, events[["delta","done","part","item","final"].index(stage):]) == (False, False)
    assert "".join(worker._response_chunks) == "无法回答"


@pytest.mark.parametrize("status,reason,pattern", [
    ("incomplete", "content_filter", "content_filter"),
    ("incomplete", "max_output_tokens", "length"),
    ("cancelled", None, "取消"),
])
def test_partial_response_keeps_true_terminal_reason(worker, monkeypatch, status, reason, pattern):
    events = [
        {"type": "response.output_text.delta", "delta": "已经收到", "item_id": "left", "content_index": 0, "output_index": 0},
        {"type": "response." + status, "response": {"id": "r", "status": status, "incomplete_details": {"reason": reason}}},
    ]
    with pytest.raises(StreamInterruptedError, match=pattern):
        _send(worker, monkeypatch, events)
    assert "".join(worker._response_chunks) == "已经收到"
