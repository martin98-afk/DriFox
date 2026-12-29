"""模型目录响应和重复工具输出的所有权。"""

import gzip

import httpx
import pytest

from plugins.conversation_engine.core.conversation.chat_session import ChatSession
from plugins.conversation_engine.core.modelmeta import models_dev_sync as sync


@pytest.mark.parametrize("status", [200, 503])
def test_model_response_does_not_cache_body(monkeypatch, status):
    payload = '{"服务商":{"models":{}}}'.encode() * 500
    sent = gzip.compress(payload)
    responses = []

    class Stream(httpx.SyncByteStream):
        def __iter__(self):
            yield sent[:15]
            yield sent[15:]

    def serve(_request):
        response = httpx.Response(status, headers={"Content-Encoding": "gzip"}, stream=Stream())
        responses.append(response)
        return response

    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(serve), **kw))
    assert sync._fetch_url("https://example.invalid/catalog") == (payload if status == 200 else None)
    assert responses[0].is_closed
    with pytest.raises(httpx.ResponseNotRead):
        _ = responses[0].content


def test_only_equal_tool_results_are_shared_within_history():
    def message(i, tail):
        return {"role": "tool", "tool_call_id": str(i), "name": "read", "content": "文" * 2048 + tail}

    raw = [message(1, "A"), message(2, "A"), message(3, "B"), message(4, "长尾"), message(5, "A")]
    assert raw[0]["content"] is not raw[1]["content"]
    session = ChatSession(messages=raw)
    for _ in range(2):
        history = session.messages
        assert history[0]["content"] is history[1]["content"] is history[4]["content"]
        assert [m["content"] for m in history] == [m["content"] for m in raw]
        assert [m["tool_call_id"] for m in history] == ["1", "2", "3", "4", "5"]
        assert raw[0]["content"] is not raw[1]["content"]
        history[0]["content"] = "changed"
        assert history[1]["content"] == raw[0]["content"]
        session._messages_loader = lambda _sid: raw
        assert session.release_messages() == len(raw)
