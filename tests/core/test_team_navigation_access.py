"""通过插件能力检查历史点击与来信导航的边界。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.qt_frontend.capabilities import history_core
from plugins.session_backend import dependencies
from plugins.session_backend.services import team_restore


@pytest.fixture
def scope(monkeypatch):
    host, manager, history = Mock(), Mock(), Mock()
    manager.get_member_run_id.return_value = ""
    manager.get_members.return_value = []
    history.get_team_sessions_by_run_id.return_value = []
    monkeypatch.setattr(dependencies, "teams", lambda: manager)
    monkeypatch.setattr(history_core, "_history", lambda: history)
    return host, manager, history


def test_history_entry_reloads_identity_and_rejects_reassigned_member(scope):
    host, manager, history = scope
    enter = history_core._team_session(host)["enter_member"]
    row = {"session_id": "member", "team_run_id": "one", "agent_name": "plan"}
    history.get_team_sessions_by_run_id.return_value = [row]
    assert not enter(dict(row, team_run_id="two"))
    assert not enter({"session_id": "member"})
    assert enter(dict(row, messages=["forged"], agent_name="leader"), message_id="mid")
    manager.get_member_run_id.return_value = "two"
    assert not enter(row)
    host._on_team_member_selected.assert_called_once_with(row, message_id="mid")


def test_removed_snapshot_cannot_trigger_restore(scope):
    host, manager, history = scope
    enter = history_core._team_session(host)["enter_member"]
    slot = {"agent_name": "plan", "window_id": "former"}
    history.frontend_team_restore_snapshot.return_value = {"snapshots": []}
    assert not enter(dict(slot, team_run_id="one"))
    history.frontend_team_restore_snapshot.return_value = {"snapshots": [slot]}
    manager.get_member_run_id.return_value = "two"
    assert not enter(dict(slot, team_run_id="one"))
    host._on_team_member_selected.assert_not_called()


def test_mail_rejects_stale_recipient_and_reassigned_target(scope):
    host, manager, history = scope
    host.session_manager.get_current_session.return_value = SimpleNamespace(
        session_id="me", metadata={"team": {"run_id": "one"}}
    )
    history.get_team_sessions_by_run_id.return_value = [{"session_id": "other", "team_run_id": "one"}]
    navigate = history_core._team_member_open(host)
    manager.get_member_run_id.return_value = "two"
    assert not navigate("other")
    manager.get_member_run_id.side_effect = lambda sid: "one" if sid == "me" else "two"
    assert not navigate("other")
    host.window()._select_team_member.assert_not_called()


def test_restore_never_reassigns_another_teams_session(scope):
    _, manager, history = scope
    manager.get_member_run_id.return_value = "another"
    history.frontend_team_restore_snapshot.return_value = {
        "members": [{"session_id": "busy", "team_run_id": "one", "agent_name": "plan"}],
        "snapshots": [{"window_id": "busy", "agent_name": "plan"}],
    }
    create = Mock()
    assert not team_restore.restore(history, manager, Mock(), create, "one")
    manager.join_team.assert_not_called()
    create.assert_not_called()
