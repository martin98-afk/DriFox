"""团队换轮与入队契约，不依赖 Qt 窗口。"""

from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from plugins.session_backend.services import team_round


@pytest.fixture
def manager(monkeypatch):
    manager = Mock()
    monkeypatch.setattr(team_round, "teams", lambda: manager)
    return manager


def test_options_keep_selected_run_and_order(manager):
    manager.get_template_for_run_id.return_value = {"agents": [{"agent_name": "plan"}]}
    manager.get_members.return_value = [{"agent_name": n} for n in ("build", "plan", "build")]
    assert team_round.member_options("other", "selected") == {"run_id": "selected", "roles": ["plan", "build"]}
    manager.get_member_run_id.assert_not_called()
    manager.get_template_for_run_id.assert_called_once_with("selected")
    manager.get_members.assert_called_once_with(run_id="selected")


def test_new_task_preserves_each_members_own_selection(manager):
    manager.get_member_run_id.return_value = "authoritative"
    manager.get_members.return_value = [
        {"window_id": "a", "agent_name": "leader", "model_profile": "high"},
        {"window_id": "b", "agent_name": "leader"},
    ]
    manager.get_template_for_run_id.return_value = {"name": "team"}
    manager.advance_run.return_value = "next"
    history = Mock()
    history.get_session_header.side_effect = lambda sid: {
        "metadata": {"model": {"model_name": sid}, "agent_runtime": "rt-" + sid}
    }
    create = Mock(side_effect=[SimpleNamespace(session_id="first"), SimpleNamespace(session_id="second")])
    result = team_round.new_task(history, create, "a", "stale")
    manager.get_members.assert_called_once_with(run_id="authoritative")
    manager.advance_run.assert_called_once_with("authoritative", ["a", "b"])
    assert manager.leave_team.call_args_list == [call("a"), call("b")]
    assert result == {"status": "ok", "run_id": "next", "count": 2, "first": "first"}
    for index, sid in enumerate(("a", "b")):
        args = create.call_args_list[index].kwargs
        assert args["model_selection"] == {"model_name": sid}
        assert args["agent_runtime"] == "rt-" + sid
        assert args["model_profile"] == ("" if index else "high")
        assert args["is_leader"] is (index == 0)


def test_new_task_no_longer_current(manager):
    manager.get_member_run_id.return_value = "r"
    manager.get_members.return_value = [{"window_id": "a", "agent_name": "build"}]
    manager.advance_run.return_value = ""
    create = Mock()
    assert team_round.new_task(None, create, "a", "r") == {"status": "changed"}
    manager.leave_team.assert_not_called()
    create.assert_not_called()


def test_spawn_uses_origin_and_first_matching_role(manager):
    backend = Mock()
    backend.get_current_session.return_value = SimpleNamespace(metadata={"agent_runtime": "origin-runtime"})
    create = Mock(return_value=SimpleNamespace(session_id="one"))
    team_round.spawn(
        backend, create, [{"agent_name": "plan", "model_profile": " HIGH "}, "plan"],
        run_id="r", team_label="label", team_name="team", leader_agent="plan", origin_session="source",
    )
    backend.get_current_session.assert_called_once_with("source")
    assert [entry.kwargs["is_leader"] for entry in create.call_args_list] == [True, False]
    assert create.call_args_list[0].kwargs["model_profile"] == "high"
    assert all(entry.kwargs["agent_runtime"] == "origin-runtime" for entry in create.call_args_list)
