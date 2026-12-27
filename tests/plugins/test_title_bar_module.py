# -*- coding: utf-8 -*-
"""TitleBarModule：属性契约 + compose 集成

契约属性集（源 main_widget.setup_ui L2878-L3013 全量 self.* → host.setattr）：
- _project_branch_container _project_avatar _branch_widget
- _project_label title_edit diff_btn
（共 6 项；其余 balance_display / coding_plan_ring / _coding_plan_hidden /
context_usage_ring 亦由 build 设置，此处聚焦会话栏契约）
注：极简化后 _pb_separator（三角连接符）已移除；2026-12-12 Codex 式标题栏后
_proj_avatar 是文件夹 icon 按钮、_project_label 可见（项目名），右上三点
「更多」按钮（_share_btn）退场，会话菜单改由标题自身弹出。
"""

import pytest

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

pytest.importorskip("PyQt5.QtWidgets")

_CONTRACT_ATTRS = (
    "_project_branch_container",
    "_project_avatar",
    "_branch_widget",
    "_project_label",
    "title_edit",
    "diff_btn",
)



def test_module_id():
    from plugins.qt_frontend.widgets.modules.title_bar_module import TitleBarModule

    assert TitleBarModule.module_id == "title_bar"


def test_compose_builds_title_bar(fresh_registry, qapp):
    from PyQt5.QtWidgets import QVBoxLayout, QWidget

    from plugins.qt_frontend.widgets.modules.title_bar_module import TitleBarModule
    from plugins.qt_frontend.widgets.ui_composition import compose

    fresh_registry.register_ui_module("title_bar", TitleBarModule, plugin_name="system")

    class _Host(QWidget):
        pass

    host = _Host()

    def _ensure_layout(h):
        if h.layout() is None:
            QVBoxLayout(h)

    report = compose(host, ["title_bar"], root_layout_factory=_ensure_layout)

    assert report["title_bar"] == "system"
    assert not hasattr(host, "_history_questions_btn")
    # 右上三点「更多」按钮退场：会话菜单挂在标题下拉上
    assert not hasattr(host, "_share_btn")
    for attr in _CONTRACT_ATTRS:
        assert hasattr(host, attr), f"missing host attribute: {attr}"
    assert hasattr(host.title_edit, "menuRequested"), "标题必须能发会话菜单请求"
    assert host._project_label.isVisibleTo(host), "项目名必须可见（文件夹 icon + 项目名）"


def test_current_chat_menu_dispatch(qapp, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from PyQt5.QtWidgets import QMenu, QVBoxLayout, QWidget

    from plugins.qt_frontend.widgets.modules.title_bar_module import TitleBarModule

    host = QWidget()
    QVBoxLayout(host)
    session = SimpleNamespace(session_id="current", messages=[{"role": "user", "content": "hi"}])
    host.session_manager = Mock()
    host.session_manager.get_current_session.return_value = session
    host.history_manager = Mock()
    host.history_manager.get_pin_state.return_value = False
    host._is_streaming = False
    host._notify_history_data_changed = Mock()
    host._refresh_chat_tree = Mock()
    host._on_share_clicked = Mock()
    host._safe_duplicate_window = Mock()
    host._remove_current_chat = Mock()
    TitleBarModule().build(host)

    def click(label):
        def select(menu, pos):
            action = next(a for a in menu.actions() if a.text() == label)
            return action if action.isEnabled() else None

        monkeypatch.setattr(QMenu, "exec_", select)
        # 用户路径：点标题右侧箭头 → menuRequested → 弹菜单
        host.title_edit._menu_btn.click()

    click("置顶聊天")
    host.history_manager.set_session_pinned.assert_called_with("current", True)
    host.history_manager.get_pin_state.return_value = True
    click("取消置顶")
    host.history_manager.set_session_pinned.assert_called_with("current", False)
    click("分享对话")
    host._on_share_clicked.assert_called_once_with()
    click("创建聊天分支")
    host._safe_duplicate_window.assert_called_once_with(branch=True)
    click("归档")
    host._remove_current_chat.assert_called_with("current", permanent=False)
    click("删除")
    host._remove_current_chat.assert_called_with("current", permanent=True)
    host._is_streaming = True
    click("删除")
    assert host._remove_current_chat.call_count == 2
