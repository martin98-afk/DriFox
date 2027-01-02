"""团队命令在对话框关闭后必须向后端重新确认身份和模板。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.session_backend.services import team_templates


@pytest.mark.parametrize("change", ["roles", "member", "session", "busy", "ownership"])
def test_revalidate_before_creating_a_run(monkeypatch, change):
    manager, directory, template, backend = Mock(), Mock(), Mock(), Mock()
    monkeypatch.setattr(team_templates, "teams", lambda: manager)
    monkeypatch.setattr(team_templates, "templates", lambda: directory)
    backend._ui_session_id = "source"
    backend.get_current_session.return_value = SimpleNamespace(session_id="source")
    backend.owns_session.return_value = True
    backend._is_session_pinned.return_value = False
    backend.agent_manager.list_agents.return_value = [SimpleNamespace(name="build", mode="all")]
    directory.load.return_value = template
    template.agents = [SimpleNamespace(agent_name="build", description="")]
    template.validate_agent_names.return_value = []
    before = team_templates.template_action(backend, "preview", name="demo")
    if change == "roles":
        template.agents.append(SimpleNamespace(agent_name="review", description=""))
    elif change == "member":
        template.validate_agent_names.return_value = ["build"]
    elif change == "session":
        backend._ui_session_id = "other"
    elif change == "ownership":
        backend.owns_session.return_value = False
    else:
        backend._is_session_pinned.return_value = True
    with pytest.raises(ValueError):
        team_templates.template_action(
            backend, "load", "source", "demo", confirmed_roles=[r["agent_name"] for r in before["roles"]]
        )
    manager.start_team_run.assert_not_called()
    backend.create_detached_session.assert_not_called()
