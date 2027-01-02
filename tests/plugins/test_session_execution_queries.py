from types import SimpleNamespace
from unittest.mock import Mock

from plugins.session_backend.services import execution_queries
from plugins.session_service.services import _agent_presets


def test_agent_options_and_recheck():
    manager = Mock()
    backend = SimpleNamespace(agent_manager=manager)
    member = SimpleNamespace(name="helper", mode="subagent", description=" reviewer ", permission={"*": "deny"})
    manager.list_agents.return_value = [member, SimpleNamespace(name="main", mode="primary")]
    assert execution_queries.member_options(backend) == [{"value": "helper", "description": "reviewer"}]
    manager.list_agents.assert_called_once_with(include_hidden=False)
    manager.get_agent.return_value = member
    read = _agent_presets(lambda: manager)
    read("helper")["permission"].clear()
    assert member.permission == {"*": "deny"}
    manager.get_agent.return_value = None
    assert execution_queries.spawn_roles(backend, [{"agent_name": "helper"}]) == ([], ["helper"])
    assert read("helper") is None


def test_unready_workspace_does_not_cache_empty_value():
    backend = SimpleNamespace(memory_manager=None)
    assert execution_queries.workspace_extras(backend, "p", "/project") is None
    backend.memory_manager = Mock()
    backend.memory_manager.additional_workspaces.return_value = ["/source"]
    assert execution_queries.workspace_extras(backend, "p", "/project") == ["/source"]


def test_runtime_selection_cannot_update_detached_view(monkeypatch):
    from plugins.session_backend import dependencies

    change = Mock(return_value=True)
    monkeypatch.setattr(dependencies, "agent_runtimes", SimpleNamespace(set_session_choice=change))
    backend = Mock(_ui_session_id="a")
    session = SimpleNamespace(session_id="a")
    backend.session_manager.get_current_session.return_value = session
    backend.owns_session.return_value = False
    assert not execution_queries.select_runtime(backend, "a", "driver")
    backend.owns_session.return_value = True
    assert not execution_queries.select_runtime(backend, "b", "driver")
    assert execution_queries.select_runtime(backend, "a", "driver")
    change.assert_called_once_with(session, "a", "driver")
