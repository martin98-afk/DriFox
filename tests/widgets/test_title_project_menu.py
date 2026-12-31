# -*- coding: utf-8 -*-
"""标题栏项目胶囊：点击向下弹出新建会话页同一项目菜单（不再打开历史面板）。

背景（2026-12-29 用户反馈）：会话标题栏点项目胶囊（DriFox）应像新建会话页的
项目入口一样，在胶囊下方弹出同一项目菜单（搜索项目 + 项目列表 + 临时会话 |
新建项目），而不是打开历史会话面板并展开项目选择器。
"""

from types import SimpleNamespace

import pytest
from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtWidgets import QPushButton, QVBoxLayout, QWidget

pytest.importorskip("PyQt5.QtWidgets")

from plugins.qt_frontend.widgets.modules.title_bar_module import TitleBarModule  # noqa: E402
from plugins.qt_frontend.widgets.project_tray import ProjectTray, _ProjectMenu  # noqa: E402


def _visible_menu(parent):
    return next((m for m in parent.findChildren(_ProjectMenu) if m.isVisible()), None)


def test_title_bar_project_chip_wires_project_menu(qapp):
    """标题栏项目胶囊点击 → 宿主 _toggle_project_menu（不是历史面板入口）。"""
    calls = []

    class _Host(QWidget):
        def _toggle_project_menu(self):
            calls.append("toggle")

    host = _Host()
    QVBoxLayout(host)
    TitleBarModule().build(host)
    host._project_avatar.click()
    assert calls == ["toggle"]


def test_toggle_project_menu_opens_below_title_chip(qapp, qtbot):
    """_toggle_project_menu：以标题栏胶囊为锚点向下弹出，欢迎托盘隐藏也能弹。"""
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    host = QWidget()
    qtbot.addWidget(host)
    host.resize(900, 640)
    layout = QVBoxLayout(host)
    chip = QPushButton("DriFox", host)
    layout.addWidget(chip)
    layout.addStretch(1)
    tray = ProjectTray("DriFox", lambda: ["DriFox", "其他项目"], host, host=host)
    tray.setVisible(False)  # 会话内欢迎页托盘隐藏（真实会话态）
    host.show()
    qapp.processEvents()

    stub = SimpleNamespace(
        _project_tray=tray,
        _project_avatar=chip,
        _current_project="DriFox",
        _is_temp_scope=False,
    )
    OpenAIChatToolWindow._toggle_project_menu(stub)

    menu = _visible_menu(chip)
    assert menu is not None, "标题栏项目胶囊点击未弹出项目菜单"
    try:
        assert menu.tray is tray, "标题栏项目菜单应复用欢迎页托盘的数据与信号"
        chip_bottom = chip.mapToGlobal(QPoint(0, chip.height())).y()
        assert menu.geometry().top() >= chip_bottom, "项目菜单应向下弹出在胶囊下方"
        assert abs(menu.geometry().left() - chip.mapToGlobal(QPoint()).x()) <= 1
        assert menu.projects.item(0).text() == "DriFox"
        assert [b.text() for b in menu.findChildren(QPushButton)] == ["临时会话", "新建项目"]
        menu.search.setText("其他")
        with qtbot.waitSignal(tray.projectSelected) as chosen:
            qtbot.keyClick(menu.search, Qt.Key.Key_Return)
        assert chosen.args == ["其他项目"]
    finally:
        if menu.isVisible():
            menu.close()


def test_session_temporary_action_enters_temp_draft(qapp, monkeypatch):
    """会话内菜单点「临时会话」= 新建临时对话页；不把当前会话转临时态。"""
    import plugins.qt_frontend.main_widget as mw
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    calls = []
    tm = SimpleNamespace(enter_new_chat=lambda **kw: calls.append(("enter_new_chat", kw)))
    monkeypatch.setattr(mw.TabManagerWindow, "get_instance", staticmethod(lambda: tm))
    stub = SimpleNamespace(
        _is_temp_scope=False,
        _welcome_layout_active=False,
        set_temp_scope=lambda enabled: calls.append(("set_temp_scope", enabled)),
        input_area=SimpleNamespace(setFocus=lambda: calls.append(("focus",))),
    )
    OpenAIChatToolWindow._select_welcome_temporary(stub)
    assert calls == [("enter_new_chat", {"temp_scope": True})]


def test_welcome_temporary_action_toggles_blank_draft(qapp):
    """欢迎页项目菜单点「临时会话」保持原语义：当前空白草稿切临时态。"""
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    calls = []
    stub = SimpleNamespace(
        _is_temp_scope=False,
        _welcome_layout_active=True,
        set_temp_scope=lambda enabled: calls.append(("set_temp_scope", enabled)),
        input_area=SimpleNamespace(setFocus=lambda: calls.append(("focus",))),
    )
    OpenAIChatToolWindow._select_welcome_temporary(stub)
    assert calls == [("set_temp_scope", True), ("focus",)]
