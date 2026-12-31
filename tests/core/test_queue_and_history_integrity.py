"""撤回、重放和原地更新历史时的消息一致性。"""

import pytest

from plugins.session_backend.core.conversation.chat_session import ChatSession
from plugins.session_backend.core.conversation.message_content import consolidate_messages
from plugins.session_backend.core.conversation.service import ConversationService
from plugins.session_events import events as ev
from tests.core.test_session_snapshot_alignment import repo as repo


@pytest.mark.parametrize("operation", ["withdraw", "cancel", "drop", "stop", "fail"])
def test_removed_request_cannot_be_replayed(operation):
    calls = []
    service = ConversationService(dispatcher=lambda sid, req: calls.append(req.request_id))
    try:
        service.send("s", "第一条", request_id="active")
        service.send("s", "原文", request_id="removed", followup=True)
        if operation == "withdraw":
            assert service.edit_followup("s", "removed")
        elif operation == "cancel":
            assert service.cancel_request("s", "removed")
        elif operation == "drop":
            assert service.drop_pending("s") == 1
        elif operation == "stop":
            assert service.stop("s")
        else:
            service.publish("s", ev.RUN_FINISHED, {"request_id": "active", "ok": False})
        service.send("s", "原文", request_id="removed", followup=True)
        assert not service.is_pending("s", "removed")
        if service.is_pending("s", "active"):
            service.publish("s", ev.RUN_FINISHED, {"request_id": "active", "ok": True})
            assert service.send("s", "实际需要发送", request_id="fresh", parent_request_id="active", followup=True)
        else:
            service.send("s", "重新发送", request_id="fresh")
        assert calls == ["active", "fresh"]
    finally:
        service.forget_session("s")


def test_forget_and_recreate_during_started_does_not_dispatch_retired_request():
    calls = []
    service = ConversationService(dispatcher=lambda sid, req: calls.append(req.content))

    def replace(sid, event):
        if event["type"] == ev.RUN_STARTED:
            service.forget_session(sid)
            service.send(sid, "新消息", request_id="same")

    service.subscribe("s", replace)
    try:
        service.send("s", "旧消息", request_id="same")
        assert calls == ["新消息"]
    finally:
        service.forget_session("s")


@pytest.mark.parametrize(
    "role,field,value",
    [
        ("tool", "success", False),
        ("tool", "arguments", {"path": "result.txt"}),
        ("tool", "artifacts", [{"path": "result.txt", "name": "报告"}]),
        ("tool", "trace_phases", {"exec": 78.0}),
        ("tool", "diff", "-a\n+b"),
        ("tool", "_parallel_ids", ["c1", "c2"]),
        ("tool", "name", "write_file"),
        ("user", "_input_attachments", ["原始文件.txt"]),
        ("user", "_raw_input_text", "读取 [[原始文件.txt]]"),
        ("user", "_session_refs", [{"start": 0, "title": "前情", "session_id": "other"}]),
        ("user", "params", {"source": "menu"}),
        ("assistant", "round_id", "round2"),
    ],
)
def test_tail_metadata_reaches_database_even_after_first_save(repo, role, field, value):
    message = {"role": role, "content": "内容"}
    if role == "tool":
        message["tool_call_id"] = "c1"
    session = ChatSession(messages=[message])
    assert repo.save(session.to_dict())
    session.messages[-1][field] = value
    session.bump_messages_version()
    assert repo.save(session.to_dict())
    restored = repo.get_full_messages(session.session_id)[-1]
    assert restored.get(field) == value, restored


@pytest.mark.parametrize("field", ["arguments", "ptc_trace", "params", "_session_snapshots"])
def test_mutable_values_do_not_rewrite_old_snapshots(field):
    if field in ("arguments", "ptc_trace"):
        msg = {"role": "tool", "tool_call_id": "a", "content": "ok"}
    else:
        msg = {"role": "user", "content": "@前情", "_session_refs": [{"session_id": "a", "start": 0, "title": "前情"}]}
    msg[field] = {"a": {"name": "旧"}}
    messages = [msg]
    before = consolidate_messages(messages)
    msg[field]["a"]["name"] = "新"
    after = consolidate_messages(messages)
    assert before[0][field]["a"]["name"] == "旧"
    assert after[0][field]["a"]["name"] == "新"


@pytest.mark.parametrize("broken", ["legacy", ["old"], 42])
def test_one_unreadable_tool_entry_does_not_hide_other_calls_or_history(repo, broken):
    valid = {"id": "ok", "function": {"name": "read", "arguments": "{}"}}
    messages = [
        {"role": "user", "content": "问题"},
        {"role": "assistant", "content": "已有正文", "tool_calls": [{"id": "bad", "function": broken}, valid]},
        {"role": "tool", "tool_call_id": "ok", "content": "结果"},
    ]
    session = ChatSession(messages=messages)
    assert repo.save(session.to_dict())
    restored = repo.get_full_messages(session.session_id)
    assert [row["content"] for row in restored] == ["问题", "已有正文", "结果"]
    assert [call["id"] for call in restored[1]["tool_calls"]] == ["ok"]


@pytest.mark.parametrize("field,value", [("tool_calls", 42), ("elapsed", "未知"), ("elapsed", {}), ("elapsed", "nan")])
def test_invalid_optional_metadata_does_not_block_reopening_text(field, value):
    raw = {"role": "assistant", "content": "可恢复正文", field: value}
    assert consolidate_messages([raw]) == [{"role": "assistant", "content": "可恢复正文"}]


@pytest.mark.parametrize("role", ["user", "assistant"])
@pytest.mark.parametrize("marker", [[], {"name": "unknown"}])
def test_invalid_legacy_hook_marker_does_not_block_reopening_the_conversation(role, marker):
    messages = [{"role": role, "content": "保留这段内容", "_hook_event": marker}, {"role": "user", "content": "下一条"}]
    session = ChatSession(messages=messages)
    assert [item["content"] for item in session.messages] == ["保留这段内容", "下一条"]
    assert "_hook_event" not in session.messages[0]


def test_withdrawal_listener_cannot_reinsert_the_same_request():
    service = ConversationService()
    seen = []

    def replay(sid, event):
        if event.get("dropped"):
            seen.append(service.send(sid, "不应重发", request_id=event["request_id"], followup=True))

    service.subscribe("s", replay)
    try:
        service.send("s", "第一条", request_id="first")
        service.send("s", "排队中", request_id="q", followup=True)
        assert service.edit_followup("s", "q")
        assert seen == [""]
        assert service.pending_count("s") == 0
    finally:
        service.forget_session("s")
