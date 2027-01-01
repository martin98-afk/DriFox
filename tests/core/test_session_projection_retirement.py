"""会话投影随正文、投递状态和清空操作一起更新。"""

from unittest.mock import MagicMock, Mock

import pytest

from plugins.session_backend.core.conversation import message_content as content
from plugins.session_backend.core.conversation.backend import ChatBackend
from plugins.session_backend.core.conversation.chat_session import ChatSession


def test_clearing_released_history_does_not_read_it_back():
    session = ChatSession(messages=[{"role": "user", "content": "已归档"}])
    loader = session._messages_loader = Mock(return_value=session.messages.copy())
    assert session.release_messages() == 1
    version = session._messages_version
    session.clear()
    loader.assert_not_called()
    assert session.messages == [] and not session.messages_released
    assert session._messages_version == version + 1


def test_clear_releases_derived_history_and_old_usage():
    session = ChatSession(messages=[{"role": "assistant", "content": "旧消息"}])
    session.context_usage = 122
    session.record_prompt_usage(222, from_api=True)
    messages = session.messages
    view = session.get_context_messages()
    session.clear()
    assert session.context_usage == session.message_count == session.last_api_prompt_tokens == 0
    assert messages is session.messages and not messages
    assert all(key[0] != id(messages) for key in content._get_consolidate_cache()["_entries"])
    messages.append({"role": "assistant", "content": "新消息"})
    assert session.get_context_messages()[0]["content"] == "新消息"
    assert view[0]["content"] == "旧消息"


@pytest.mark.parametrize(
    "change",
    [
        {"content": "新回复"},
        {"reasoning_content": "新思路"},
        {"_partial": True},
        {"_identity": {"name": "乙"}},
        {"_output_phase": "final"},
    ],
)
def test_equal_length_tail_replacement_updates_projection(change):
    session = ChatSession(messages=[{"role": "assistant", "content": str(i)} for i in range(40)])
    session.messages[-1].update(content="旧回复", reasoning_content="旧思路")
    before = session.get_context_messages()
    session.messages[-1].update(change)
    session.bump_messages_version()
    after = session.get_context_messages()
    assert after[-1] == content.normalize_message(session.messages[-1])
    assert after[0] is before[0] and before[-1] != after[-1]
    assert session.get_context_messages() is after


def test_pending_projection_tracks_both_kinds_of_input_across_tail_edits():
    session = ChatSession(messages=[{"role": "assistant", "content": str(i)} for i in range(40)])
    session.messages.extend(
        [
            {"role": "invalid"},
            {"role": "user", "content": "待插话", "_interject_pending": True},
            {"role": "user", "content": "邮件", "_subagent_mail": {"pending": True}},
        ]
    )
    before = session.to_dict()["messages"]
    assert len(before) == 42 and len(session.get_context_messages()) == 40
    session.messages.append({"role": "assistant", "content": "继续"})
    assert [row["content"] for row in session.get_context_messages()[-2:]] == ["39", "继续"]
    session.messages[-3].pop("_interject_pending")
    assert [row["content"] for row in session.get_context_messages()[-2:]] == ["待插话", "继续"]
    session.messages[-2]["_subagent_mail"].pop("pending")
    assert session.get_context_messages() is session.to_dict()["messages"]
    assert len(session.get_context_messages()) == 43
    assert before[-1]["_subagent_mail"]["pending"]


def test_mail_outside_tail_window_is_invalidated_on_delivery_and_reply(monkeypatch):
    from plugins.session_backend.core.conversation import backend as backend_module

    session = ChatSession()
    session.messages.extend(
        [
            {"role": "assistant", "content": "开始"},
            {"role": "assistant", "content": "等待"},
            {
                "role": "user",
                "content": "请确认",
                "_delivery_id": "id",
                "_subagent_mail": {"pending": True, "kind": "question", "body": "请确认"},
            },
            *({"role": "assistant", "content": f"结果 {i}"} for i in range(40)),
        ]
    )
    assert len(session.get_context_messages()) == 42
    ChatBackend._set_mail_pending(session, "id", False)
    assert len(session.get_context_messages()) == 43
    backend = MagicMock(_service=None)
    backend._session_by_id.return_value = session
    monkeypatch.setattr(backend_module, "dispatch", Mock(is_owner_thread=lambda: True))
    ChatBackend.mark_mail_answered(backend, session.session_id, "id")
    assert session.to_dict()["messages"][2]["_subagent_mail"]["answered"] is True


def test_sweep_submits_both_steps_without_waiting(monkeypatch):
    from concurrent.futures import Future

    from plugins.session_service import connection

    tasks = []
    monkeypatch.setattr(connection, "submit", lambda op, callback, *args: tasks.append((op, callback, args)))
    connection.activity("schedule_sweep")()
    bind, ready, args = tasks.pop()
    assert bind is connection._activity and args == ("sweep",)
    operation = object()
    result = Future()
    result.set_result(operation)
    ready(result)
    sweep, finished, args = tasks.pop()
    assert sweep is operation and not args
    finished(result)
    assert not tasks
