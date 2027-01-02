# -*- coding: utf-8 -*-
"""新建项目后 Tab 项目图标同步回归测试

背景：切换已有项目（_on_project_selected）末尾会调用 _update_tab_icon 同步
Tab 面板的项目图标；而新建项目（_on_new_project_created）曾缺失该调用，
导致新建项目后 Tab 图标停留在旧项目（仅依赖 windowTitleChanged 信号间接触发，
标题未变化时永不更新）。
"""

import ast
from unittest.mock import MagicMock, call

from tests.main_window_source import method_module, method_node


def _change_project(monkeypatch, *, archive=False, tabs=True):
    """执行真实窗口方法，归档时手动交付后台完成通知，记录工作区、会话和图标的先后顺序。"""
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
    from plugins.qt_frontend.widgets import tab_manager_window

    method = "_on_archive_project" if archive else "_on_new_project_created"
    project = method_module(method)
    host = MagicMock(_current_project="旧项目", _is_streaming=False, _is_destroyed=False, _is_temp_scope=False)
    host._archiving_projects = set()
    host.cfg.enable_tab_manager.value = tabs
    host.cfg.enable_tab_manager.__bool__.return_value = True
    manager = MagicMock(_windows=[object(), host])
    events = MagicMock()
    host._sync_working_directory = events.sync
    host._create_new_session = events.create
    state = MagicMock()
    state.project_removed.return_value = "默认项目"
    monkeypatch.setattr(project, "base_state", state)
    monkeypatch.setattr(project.TabManagerWindow, "get_instance", lambda: manager)
    monkeypatch.setattr(tab_manager_window, "_update_tab_icon", events.icon)
    if archive:
        monkeypatch.setattr(project, "_bottom_notice", MagicMock())
        OpenAIChatToolWindow._on_archive_project(host, "旧项目")
        submit = host.history_manager.archive_project_async
        submit.assert_called_once()
        events.icon.assert_not_called()
        submit.call_args.kwargs["on_done"]([], True)
        state.project_removed.assert_called_once_with("旧项目", "旧项目")
        assert host._current_project == "默认项目"
    else:
        OpenAIChatToolWindow._on_new_project_created(host, "新项目")
        assert host._current_project == "新项目"
    return events


def test_only_refresh_registered_tabs_and_ignore_stale_index(monkeypatch):
    from plugins.qt_frontend.widgets import tab_manager_window

    project = method_module("_on_new_project_created")
    host = MagicMock()
    host.cfg.enable_tab_manager.value = True
    tabs = MagicMock(_windows=[object(), host], _window_to_index={id(host): 0})
    icon = MagicMock()
    monkeypatch.setattr(project.TabManagerWindow, "get_instance", lambda: tabs)
    monkeypatch.setattr(tab_manager_window, "_update_tab_icon", icon)
    project._refresh_project_icon(host, "项目")
    icon.assert_called_once_with(1, "项目")
    tabs._windows.remove(host)
    project._refresh_project_icon(host, "不再显示")
    icon.assert_called_once()


class TestNewProjectSyncsTabIcon:
    """新建项目必须像切换项目一样显式同步 Tab 项目图标。"""

    def test_on_new_project_created_calls_update_tab_icon(self, monkeypatch):
        events = _change_project(monkeypatch)
        events.icon.assert_called_once_with(1, "新项目")

    def test_on_new_project_created_icon_sync_inside_tab_mode_guard(self, monkeypatch):
        events = _change_project(monkeypatch, tabs=False)
        events.icon.assert_not_called()

    def test_project_context_ready_before_new_session(self, monkeypatch):
        """工作区必须先同步，避免新会话以旧项目目录初始化。"""
        events = _change_project(monkeypatch)
        events.assert_has_calls([call.sync(), call.create(close_history=True, project_switch=True)])

    def test_new_session_before_tab_icon(self, monkeypatch):
        """新建会话后才刷新图标，不能依赖已经下线的关键文档页。"""
        events = _change_project(monkeypatch)
        events.assert_has_calls([call.create(close_history=True, project_switch=True), call.icon(1, "新项目")])
        method = method_node("_on_new_project_created")
        assert not any(isinstance(node, ast.Name) and node.id == "TAB_KEY_DOCUMENTS" for node in ast.walk(method))


class TestArchiveProjectSyncsTabIcon:
    """归档当前项目切回默认项目时，发送方也需要刷新自己的标签页图标。"""

    def test_on_archive_project_calls_update_tab_icon(self, monkeypatch):
        events = _change_project(monkeypatch, archive=True)
        events.icon.assert_called_once_with(1, "默认项目")

    def test_on_archive_project_icon_sync_inside_tab_mode_guard(self, monkeypatch):
        events = _change_project(monkeypatch, archive=True, tabs=False)
        events.icon.assert_not_called()
