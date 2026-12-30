# -*- coding: utf-8 -*-
"""实机：会话内点击标题栏项目胶囊 → 胶囊下方弹出项目菜单（不打开历史面板+选择器）。"""

import pytest
from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtTest import QTest

from plugins.qt_frontend.widgets.project_tray import _ProjectMenu

pytestmark = pytest.mark.ui


def _visible_menu(anchor):
    return next((m for m in anchor.findChildren(_ProjectMenu) if m.isVisible()), None)


@pytest.mark.ui
def test_title_project_chip_popup_in_session(ui_app, qtbot, monkeypatch):
    window = ui_app["chat_window"]
    tm = ui_app["tm"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    original_size = tm.size()
    panel_calls = []
    monkeypatch.setattr(window, "_open_project_selector_panel", lambda: panel_calls.append(True))
    try:
        window._create_new_session()
        session = window.session_manager.get_current_session()
        session.set_messages([{"role": "user", "content": "第一条消息"}])
        window._display_current_session()
        qtbot.wait(300)
        chip = window._project_avatar
        qtbot.waitUntil(chip.isVisible, timeout=5000)
        assert not window._project_tray.isVisible(), "会话内欢迎页托盘应隐藏"
        QTest.mouseClick(chip, Qt.LeftButton)
        qtbot.waitUntil(lambda: _visible_menu(chip) is not None, timeout=5000)
        menu = _visible_menu(chip)
        assert menu is not None
        assert not panel_calls, "标题栏项目胶囊不应再打开历史面板+项目选择器"
        assert menu.tray is window._project_tray
        chip_bottom = chip.mapToGlobal(QPoint(0, chip.height())).y()
        assert menu.geometry().top() >= chip_bottom, "项目菜单应向下弹出在胶囊下方"
        assert abs(menu.geometry().left() - chip.mapToGlobal(QPoint()).x()) <= 1
        assert menu.projects.count() >= 1
        assert menu.projects.item(0).text() == window._current_project
        assert [b.text() for b in menu.findChildren(type(menu.temporary_action))] == ["临时会话", "新建项目"]
        menu.close()
        qtbot.waitUntil(lambda: _visible_menu(chip) is None, timeout=5000)
    finally:
        tm.resize(original_size)
