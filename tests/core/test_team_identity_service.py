"""本地合成会话，不读取真实团队目录。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.session_backend.services import team_identity as service


@pytest.fixture
def roster(monkeypatch):
    manager = Mock()
    manager.get_members.return_value = [{"window_id": "old", "run_id": "r", "agent_name": "review"}]
    monkeypatch.setattr(service, "teams", lambda: manager)
    return manager


@pytest.mark.parametrize("case", ["left", "other", "role", "stale", "missing", "wrong_session"])
def test_restore_rejects_stale_identity(roster, case):
    session = SimpleNamespace(session_id="old", metadata={})
    header = dict(session_id="old", team_run_id="r", agent_name="review")
    history = Mock()
    history.peek_session_record.return_value = header.copy()
    if case == "left":
        roster.get_members.return_value = []
        session.metadata["past_team_runs"] = ["r"]
    if case == "other":
        roster.get_members.return_value[0]["run_id"] = "other"
    if case == "role":
        roster.get_members.return_value[0]["agent_name"] = "other"
    if case == "stale":
        history.peek_session_record.return_value["team_run_id"] = ""
    if case == "missing":
        roster.get_members.return_value = []
        history.peek_session_record.return_value = None
    if case == "wrong_session":
        session.session_id = "elsewhere"
    assert not service.restore_identity(session, "old", header, history)
    roster.join_team.assert_not_called()
    assert "team" not in session.metadata


@pytest.mark.parametrize("case", ["owner", "leader", "role", "target", "past", "departed"])
def test_handoff_rechecks_authority(roster, case, monkeypatch):
    backend = Mock()
    session = SimpleNamespace(metadata={})
    backend._session_by_id.return_value = session
    monkeypatch.setattr(service, "tools_team_members", SimpleNamespace(session_team_meta=lambda obj: {}))
    previous = service.handoff_source(backend, "old")
    if case == "owner":
        backend.owns_session.side_effect = lambda sid: sid != "old"
    if case == "leader":
        previous["leader"] = True
    if case == "role":
        previous["agent_name"] = "build"
    if case == "target":
        backend.history_manager.peek_session_record.return_value = {"team_run_id": "elsewhere"}
    if case == "past":
        session.metadata["past_team_runs"] = ["r"]
    if case == "departed":
        roster.get_members.return_value = []
    assert not service.transfer(backend, "new", previous)
    roster.join_team.assert_not_called()
    roster.leave_team.assert_not_called()


@pytest.mark.parametrize("case", ["project", "departed", "active", "pinned", "switched", "hidden"])
def test_join_cannot_change_scope(roster, case, monkeypatch):
    source = SimpleNamespace(session_id="new", metadata={}, is_temp=True)
    backend = Mock(current_project="local", _ui_session_id="new")
    backend.get_current_session.return_value = source
    backend._is_session_pinned.return_value = case == "pinned"
    backend.agent_manager.list_agents.return_value = [SimpleNamespace(name="review", mode="all")]
    roster.resolve_run_id_for_project.return_value = "r"
    roster.get_project_for_run_id.return_value = "local"
    monkeypatch.setattr(service, "tools_team_members", SimpleNamespace(session_team_meta=lambda session: {}))
    if case == "project":
        roster.get_project_for_run_id.return_value = "elsewhere"
    if case == "departed":
        source.metadata["past_team_runs"] = ["r"]
    if case == "active":
        roster.get_members.return_value.append({"window_id": "new", "run_id": "elsewhere"})
    if case == "switched":
        backend._ui_session_id = "other"
    with pytest.raises(ValueError):
        service.join(backend, "new", "hidden" if case == "hidden" else "review")
    roster.join_team.assert_not_called()
    backend.tool_resources.get_workdir.assert_not_called()
