"""从会话轨迹和页脚创建分支时必须尊重原始边界。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.session_backend.services.api import _history_edits


@pytest.fixture
def source():
    return SimpleNamespace(
        name="聊天 [分支]",
        is_temp=False,
        messages=[
            {"role": "invalid"},
            {"role": "user", "content": "first"},
            {"role": "assistant", "content": "answer", "tool_calls": [{"id": "unfinished"}]},
            {"role": "user", "content": "second"},
        ],
    )


def test_prefix_and_round_agree_without_mutating_source(source):
    raw = _history_edits("branch_selection", source, message_index=2)
    turn = _history_edits("branch_selection", source, round_index=0)
    assert raw["messages"] == turn["messages"]
    assert [m["content"] for m in raw["messages"]] == ["first", "answer"]
    assert "tool_calls" not in turn["messages"][-1]
    assert source.messages[2]["tool_calls"]
    assert turn["name"] == source.name
    raw["messages"][0]["content"] = "changed"
    assert source.messages[1]["content"] == "first"
    assert turn["messages"][0]["content"] == "first"


def test_reject_empty_ambiguous_stale_and_temporary_selection(source):
    for index in (-1, 0, 4):
        assert _history_edits("branch_selection", source, message_index=index) is None
    assert _history_edits("branch_selection", source, message_index=1, round_index=0) is None
    assert _history_edits("branch_selection", source, round_index=2) is None
    source.is_temp = True
    assert _history_edits("branch_selection", source, round_index=0) is None


def test_branch_entry_never_retries_with_entire_chat(source, monkeypatch):
    from plugins.qt_frontend.widgets.conversation.message_actions_mixin import MessageActionsMixin, TabManagerWindow

    tabs = Mock()
    monkeypatch.setattr(TabManagerWindow, "get_instance", lambda: tabs)
    host = Mock()
    host.session_manager.get_current_session.return_value = source
    other = Mock()
    assert MessageActionsMixin.branch_session_from_message(host, 1, other) is None
    tabs.spawn_tab.assert_not_called()
    tabs.spawn_tab.side_effect = TypeError("inside spawn")
    with pytest.raises(TypeError, match="inside spawn"):
        MessageActionsMixin.branch_session_from_message(host, 1)
    tabs.spawn_tab.assert_called_once()
    assert [m["content"] for m in tabs.spawn_tab.call_args.kwargs["branch_messages"]] == ["first"]


def test_delete_rechecks_scope_selection_and_activity(monkeypatch):
    from plugins.session_backend.services import clients

    backend = Mock(_ui_session_id="other")
    session = SimpleNamespace(session_id="a", is_temp=False)
    backend.session_manager.get_current_session.return_value = session
    monkeypatch.setattr(clients, "by_scope", lambda scope: SimpleNamespace(backend=backend) if scope == "w" else None)
    assert not _history_edits("delete_current", "missing", "a")
    assert not _history_edits("delete_current", "w", "a")
    backend._ui_session_id = "a"
    backend.owns_session.return_value = False
    assert not _history_edits("delete_current", "w", "a")
    backend.owns_session.return_value = True
    backend.session_removal_busy.return_value = True
    assert not _history_edits("delete_current", "w", "a")
    backend.session_removal_busy.return_value = False
    session.is_temp = True
    assert not _history_edits("delete_current", "w", "a")
    backend.history_manager.delete_history_by_id.assert_not_called()
    session.is_temp = False
    assert _history_edits("delete_current", "w", "a")
    backend.history_manager.delete_history_by_id.assert_called_once_with("a")


def test_revalidate_empty_cleanup_and_pin_receipt(source):
    source.session_id = "a"
    source.pin_on_first_save = True
    history = Mock()
    history.get_session_header.return_value = {"session_id": "b", "message_count": 1}
    assert not _history_edits("settle_pinned_draft", history, source)
    assert source.pin_on_first_save
    history.get_session_header.assert_called_once_with("a", allow_full_read=False)
    assert not _history_edits("discard_empty", history, source)
    source.messages = []
    source.is_temp = True
    assert _history_edits("discard_empty", history, source)
    history.delete_history_by_id.assert_not_called()
    source.is_temp = False
    history.delete_history_by_id.return_value = False
    assert not _history_edits("discard_empty", history, source)
    assert _history_edits("save_decision", source) == "discard"


def test_reject_stale_ranges_and_truncate_canonical_rows(source):
    source.set_messages = Mock()
    assert _history_edits("remove", source, 0, [(0, 3)]) == (False, 0, 0)
    source.set_messages.assert_not_called()
    assert _history_edits("truncate", source, 1)
    assert [row["content"] for row in source.set_messages.call_args.args[0]] == ["first", "answer"]


def test_skill_project_scope_toggle_and_prompt_isolation(monkeypatch):
    from plugins.qt_frontend.dependencies import command_parser
    from plugins.session_backend import dependencies

    resources = Mock()
    monkeypatch.setattr(dependencies, "base_resources", resources)
    resources.get_skill_by_name.side_effect = lambda name, project_dir: name in {"my-skill", "audit"}
    resources.load_skill.return_value = True, "body", "/project/skill"
    session = SimpleNamespace(metadata={"_pending_command": {"old": True}})
    assert command_parser.stage_skill(session, "/audit-skill --enable", "/project") == {"name": "audit", "enable": True}
    resources.load_skill.assert_not_called()
    command_parser.stage_skill(session, "/my-skill arg", "/project")
    resources.load_skill.assert_called_once_with("my-skill", project_dir="/project")
    prompt = command_parser.take_turn_prompt(session, "/my-skill arg")
    assert not session.metadata and prompt["skill"]["remainder"] == "arg"
    command_parser.stage_command(session, "new", "", prompt="current")
    command_parser.restore_turn_prompt(session, prompt)
    assert session.metadata["_pending_command"]["prompt_text"] == "current"
    assert "_pending_skill" not in session.metadata
    command_parser.clear_turn_prompt(session)
    command_parser.restore_turn_prompt(session, {"other": 1})
    assert not session.metadata


def test_rejected_interjection_restores_only_the_original_session():
    from plugins.qt_frontend.widgets.conversation.reply_mixin import ReplyMixin

    original = SimpleNamespace(metadata={})
    other = SimpleNamespace(metadata={})
    manager = Mock()
    manager.get_current_session.return_value = original

    def reject(*args, **kwargs):
        manager.get_current_session.return_value = other
        return False

    host = SimpleNamespace(
        session_manager=manager,
        _worker_actually_busy=lambda: True,
        _interject_message=reject,
        _restore_busy_turn_prompt=ReplyMixin._restore_busy_turn_prompt,
    )
    prompt = {"command": {"command_name": "audit", "prompt_text": "private"}}
    ReplyMixin._dispatch_busy_send(host, "/audit", [], "interject", False, turn_prompt=prompt)
    assert original.metadata["_pending_command"] == prompt["command"]
    assert other.metadata == {}
