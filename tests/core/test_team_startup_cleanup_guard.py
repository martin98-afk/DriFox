from types import SimpleNamespace
from unittest.mock import Mock

from plugins.qt_frontend.widgets.conversation.team_mixin import TeamConversationMixin


def test_skip_cleanup_without_history(monkeypatch):
    from plugins.qt_frontend import dependencies

    teams = Mock()
    monkeypatch.setattr(dependencies, "teams", lambda: teams)
    TeamConversationMixin._sync_active_windows_to_team_manager(
        SimpleNamespace(_window_id="win_01", _is_destroyed=False)
    )
    teams.set_active_window_ids.assert_not_called()


def test_skip_cleanup_when_persisted_members_unavailable(monkeypatch):
    from plugins.qt_frontend import dependencies, window_registry

    teams = Mock()
    teams.get_team_run_ids.return_value = ["run"]
    monkeypatch.setattr(dependencies, "teams", lambda: teams)
    monkeypatch.setattr(window_registry, "alive_window_instances", lambda: [])
    history = Mock()
    history.get_team_sessions_by_run_id.side_effect = OSError("not ready")
    TeamConversationMixin._sync_active_windows_to_team_manager(
        SimpleNamespace(_window_id="win_01", _is_destroyed=False, history_manager=history)
    )
    teams.set_active_window_ids.assert_not_called()


def test_keep_durable_members_even_without_loaded_windows(monkeypatch):
    from plugins.qt_frontend import dependencies, window_registry

    teams = Mock()
    teams.get_team_run_ids.return_value = ["run"]
    monkeypatch.setattr(dependencies, "teams", lambda: teams)
    monkeypatch.setattr(window_registry, "alive_window_instances", lambda: [])
    history = Mock()
    history.get_team_sessions_by_run_id.return_value = [{"session_id": "durable-1"}, {"session_id": "durable-2"}]
    TeamConversationMixin._sync_active_windows_to_team_manager(
        SimpleNamespace(_window_id="win_01", _is_destroyed=False, history_manager=history)
    )
    teams.set_active_window_ids.assert_called_once_with({"win_01", "durable-1", "durable-2"})


def test_partial_team_restore_repairs_only_missing_current_run_members(monkeypatch):
    from plugins.qt_frontend.widgets.conversation import team_mixin

    leader = {"window_id": "leader", "agent_name": "leader", "busy_status": "busy", "joined_at": 1}
    plan = {"window_id": "plan", "agent_name": "plan"}
    current = [leader]
    manager = Mock()
    manager.get_members.side_effect = lambda **kw: list(current)
    manager.get_leader_window_id.return_value = "leader"
    manager.is_team_member.side_effect = lambda sid: sid in ("leader", "other-run")
    manager.join_team.side_effect = lambda **kw: current.append(plan)
    history = Mock()
    history.get_team_sessions_by_run_id.return_value = [
        {"session_id": "leader", "agent_name": "leader", "team_run_id": "run"},
        {
            "session_id": "plan",
            "agent_name": "plan",
            "team_run_id": "run",
            "team_name": "team",
            "metadata": {"team_model_profile": "fast"},
        },
        {"session_id": "departed", "agent_name": "build", "team_run_id": ""},
        {"session_id": "other-run", "agent_name": "build", "team_run_id": "run"},
    ]
    host = Mock()
    monkeypatch.setattr(team_mixin.TabManagerWindow, "get_instance", lambda: host)
    owner = SimpleNamespace(_get_team_manager=lambda: manager, history_manager=history, backend=Mock())
    TeamConversationMixin._on_team_restore_requested(owner, "run")
    manager.join_team.assert_called_once_with(
        window_id="plan", agent_name="plan", run_id="run", team_label="team", model_profile="fast"
    )
    assert current[0] is leader and current[0]["busy_status"] == "busy"
    owner.backend.register_owned_session.assert_called_once_with(history.get_team_sessions_by_run_id.return_value[1])
    host._request_history_activation.assert_called_once_with("leader", member=True)
