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


@pytest.mark.parametrize("event", [ev.RUN_STOPPED, ev.RUN_FINISHED])
def test_failed_or_stopped_request_is_remembered_after_runtime_release(event):
    calls = []
    service = ConversationService(dispatcher=lambda sid, req: calls.append((sid, req.request_id)))
    try:
        service.send("s", "问题", request_id="first")
        del service._completed  # 模拟热重载前已在运行的旧实例
        service.publish("s", event, {"request_id": "first", "ok": False})
        assert service.release_runtime("s")
        assert service.send("s", "问题", request_id="first") == "first"
        assert not service.send("s", "迟到", followup=True, parent_request_id="first")
        assert calls == [("s", "first")]
        service.send("other", "独立会话", request_id="first")
        service.forget_session("s")
        service.send("s", "新会话", request_id="first")
        assert calls == [("s", "first"), ("other", "first"), ("s", "first")]
    finally:
        service.forget_session("s")
        service.forget_session("other")


def test_late_followups_require_an_unbroken_chain():
    calls = []
    service = ConversationService(dispatcher=lambda sid, req: calls.append(req.request_id))
    try:
        for rid in ("first", "one", "two", "independent"):
            follow = rid in ("one", "two")
            assert service.send("s", rid, request_id=rid, followup=follow, parent_request_id="first" if follow else "")
            service.publish("s", ev.RUN_FINISHED, {"request_id": rid, "ok": True})
        assert not service.send("s", "迟到", followup=True, parent_request_id="first")
        assert calls == ["first", "one", "two", "independent"]
    finally:
        service.forget_session("s")


def test_tool_argument_edit_before_append(repo):
    call = {"id": "c1", "type": "function", "function": {"name": "read", "arguments": '{"path":"a"}'}}
    session = ChatSession(messages=[{"role": "assistant", "content": "读取", "tool_calls": [call]}])
    assert repo.save(session.to_dict())
    session.messages[-1]["tool_calls"][0]["function"]["arguments"] = '{"path":"b"}'
    session.messages.append({"role": "tool", "tool_call_id": "c1", "content": "ok"})
    session.bump_messages_version()
    assert repo.save(session.to_dict())
    restored = repo.get_full_messages(session.session_id)
    assert restored[0]["tool_calls"][0]["function"]["arguments"] == '{"path":"b"}'


@pytest.mark.parametrize("field", ["token_usage", "_model_transport"])
def test_nested_metadata_keeps_earlier_projection_stable(field):
    from plugins.session_backend.core.conversation.message_content import consolidate_messages

    messages = [{"role": "assistant", "content": "正文", field: {"detail": {"total": 12}}}]
    before = consolidate_messages(messages)
    messages[0][field]["detail"]["total"] = 34
    after = consolidate_messages(messages)
    assert before[0][field]["detail"]["total"] == 12
    assert after[0][field]["detail"]["total"] == 34
