"""团队窗口测试。运行真实窗口方法，替换 UI 和会话服务的外部依赖。"""

import ast
from functools import partial
from types import MethodType, SimpleNamespace
from unittest.mock import Mock

from tests.main_window_source import method_module, method_node


def window_calls(name: str) -> set[str]:
    """检查实际定义的调用。方法找不到时直接失败，避免禁用调用的断言误通过。"""
    return {
        fn.attr if isinstance(fn, ast.Attribute) else fn.id
        for node in ast.walk(method_node(name))
        if isinstance(node, ast.Call) and isinstance(fn := node.func, (ast.Attribute, ast.Name))
    }


def team_window(monkeypatch, manager):
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    agents = [SimpleNamespace(name=name, mode="subagent") for name in ("build", "review")]
    win = SimpleNamespace(
        backend=SimpleNamespace(agent_manager=Mock(list_agents=Mock(return_value=agents))),
        _get_team_manager=lambda: manager,
        _current_project="项目A",
        _current_session_id="source",
        _resolve_project_workdir=Mock(return_value="D:/work/DriFox"),
        _spawn_team_members=Mock(),
        _on_agent_changed=Mock(),
        _apply_agent_command_permissions=Mock(),
        _apply_team_project=Mock(),
        _apply_team_workdir=Mock(),
        _refresh_team_ui=Mock(),
        _sync_active_windows_to_team_manager=Mock(),
        _start_team_watcher=Mock(),
        _ensure_team_session_start_hooks=Mock(),
        session_manager=None,
        window=Mock(),
    )
    for name in ("_handle_team_load", "_do_join_team", "_create_team_member_session"):
        setattr(win, name, MethodType(getattr(OpenAIChatToolWindow, name), win))
    monkeypatch.setattr(method_module("_do_join_team"), "_bottom_notice", Mock())
    return win


def install_template(monkeypatch, *roles):
    from plugins.qt_frontend import dependencies
    from plugins.tool_backend.team.template_schema import Template, TemplateAgent

    template = Template(template_name="demo", agents=[TemplateAgent(agent_name=name) for name in roles])
    templates = Mock()
    templates.load.return_value = template
    monkeypatch.setattr(dependencies, "templates", lambda: templates)
    return templates


def mock_confirmation(monkeypatch, *, accept: bool):
    from plugins.qt_frontend.widgets import common_dialogs

    dialog = Mock()
    if accept:
        dialog.return_value.exec_.side_effect = lambda: dialog.return_value.confirmed.connect.call_args.args[0]()
    monkeypatch.setattr(common_dialogs, "ConfirmDialog", dialog)
    return dialog


def connect_member_service(win, *session_ids):
    """同步转交创建请求给真正的会话服务，保留会话对象供调用后核查。"""
    from plugins.session_backend.core.conversation.team_member import create_team_member

    sessions = [SimpleNamespace(session_id=sid, metadata={}, messages=[]) for sid in session_ids]
    backend = win.backend
    backend.create_detached_session = Mock(side_effect=sessions)
    backend.trigger_session_start_hook = Mock()
    backend.history_manager = Mock()
    backend.create_team_member = Mock(side_effect=partial(create_team_member, backend, manager=win._get_team_manager()))
    return sessions
