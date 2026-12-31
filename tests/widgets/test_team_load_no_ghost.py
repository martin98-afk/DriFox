# -*- coding: utf-8 -*-
"""回归测试：/team --load 不得冒出"幽灵窗口"（独立 ToolPopupDialog）。

核心断言：
1. 团队成员使用后台会话，新建和分支走唯一对话视图。
2. 个人信息卡片与 LLM 设置卡片中用于切换至多窗口模式的开关回调已被移除，
   从源头消除状态不一致。
"""

import inspect
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from tests.main_window_source import method_source

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def test_team_members_use_detached_sessions():
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
    from plugins.session_backend.core.conversation.team_member import create_team_member

    body = method_source("_create_team_member_session")
    assert "create_team_member(" in body and "create_detached_session(" not in body
    assert "backend.create_detached_session(" in inspect.getsource(create_team_member)
    assert "OpenAIChatToolWindow(" not in body and "ToolPopupDialog(" not in body
    assert not hasattr(OpenAIChatToolWindow, "_create_fresh_window")

    backend = MagicMock()
    window = MagicMock(backend=backend, _current_project="项目 A")
    window._team_member_model_selection.return_value = None
    member = OpenAIChatToolWindow._create_team_member_session(window, "build", run_id="team-A")
    assert member is backend.create_team_member.return_value
    backend.create_team_member.assert_called_once()
    request = backend.create_team_member.call_args
    assert request.args == ("build",)
    assert request.kwargs["run_id"] == "team-A" and request.kwargs["default_project"] == "项目 A"
    backend.create_detached_session.assert_not_called()


@pytest.mark.parametrize("branch", [False, True])
def test_duplicate_window_routes_to_tab_manager(branch):
    """新建和分支都进入唯一对话视图。"""
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    body = method_source("_duplicate_window")
    assert "ToolPopupDialog(" not in body
    assert "TabManagerWindow" in body and "spawn_tab" in body
    window = MagicMock()
    with patch.object(TabManagerWindow, "get_instance") as get_instance:
        manager = get_instance.return_value
        result = OpenAIChatToolWindow._duplicate_window(window, branch=branch)
    manager.complete_construction.assert_called_once_with()
    manager.spawn_tab.assert_called_once_with(window, new_session=not branch, branch=branch)
    assert result is manager.spawn_tab.return_value


def test_personal_account_row_tab_toggle_removed():
    """个人信息卡片中切换多窗口模式的回调应已移除（多窗口模式已下线）。"""
    src = (REPO_ROOT / "plugins" / "qt_frontend" / "widgets" / "cards" / "settings" / "personal_account_row.py").read_text(
        encoding="utf-8"
    )
    assert "def _on_tab_toggled" not in src, "个人信息卡片仍存在 _on_tab_toggled，多窗口切换未被下线"
    assert "def _do_tab_toggle" not in src, "个人信息卡片仍存在 _do_tab_toggle，多窗口切换未被下线"


def test_llm_settings_card_tab_toggle_removed():
    """LLM 设置卡片中切换多窗口模式的回调应已移除。"""
    src = (
        REPO_ROOT / "plugins" / "qt_frontend" / "widgets" / "cards" / "settings" / "llm_settings_card.py"
    ).read_text(encoding="utf-8")
    assert "def _on_tab_manager_toggled" not in src, (
        "LLM 设置卡片仍存在 _on_tab_manager_toggled，多窗口切换未被下线"
    )
