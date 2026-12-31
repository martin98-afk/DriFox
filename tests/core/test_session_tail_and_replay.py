"""临时 SQLite 与统一会话服务的尾部补写、重复提交回归。"""

import pytest

from tests.core.test_session_snapshot_alignment import repo as repo
from plugins.session_backend.core.conversation.chat_session import ChatSession
from plugins.session_backend.core.conversation.service import ConversationService
from plugins.session_events import events as ev


@pytest.mark.parametrize(
    "field,value",
    [
        ("token_usage", {"input": 100, "output": 20, "total": 120}),
        ("ttft_ms", 123.0),
        ("elapsed_ms", 456.0),
        (
            "tool_calls",
            [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {"name": "read", "arguments": '{"path":"new"}'},
                }
            ],
        ),
        ("_model_transport", {"channel": "http", "attempts": 1}),
        ("content", "新正文"),
    ],
)
@pytest.mark.parametrize("warm", [False, True])
def test_sqlite_after_tail_update(repo, field, value, warm):
    session = ChatSession(
        messages=[
            {"role": "user", "content": "问题"},
            {"role": "assistant", "content": "原正文"},
        ]
    )
    if warm:
        assert repo.save(session.to_dict())
    session.messages[-1][field] = value
    session.bump_messages_version()
    assert repo.save(session.to_dict())
    restored = repo.get_full_messages(session.session_id)[-1]
    assert restored.get(field) == value, restored


@pytest.mark.parametrize("after_finish", [False, True])
def test_repeat_request(after_finish):
    calls = []
    service = ConversationService(dispatcher=lambda sid, req: calls.append(req.request_id))
    try:
        service.send("s", "继续", request_id="same")
        if after_finish:
            service.publish("s", ev.RUN_FINISHED, {"request_id": "same", "ok": True})
        service.send("s", "继续", request_id="same")
        assert calls == ["same"]
    finally:
        service.forget_session("s")
