# -*- coding: utf-8 -*-
"""临时验证：工作台撑满/退出撑满（跑完删除，不留在仓库）"""
from __future__ import annotations

import pytest
from PyQt5.QtCore import pyqtSignal
from PyQt5.QtWidgets import QWidget

from app.widgets.tab_manager_window import TabManagerWindow


@pytest.fixture(autouse=True)
def _reset_tab_manager_singleton():
    from app.tray_manager import TrayManager

    TabManagerWindow._instance = None
    TrayManager.get_instance()._tab_manager_window = None
    yield
    TabManagerWindow._instance = None
    TrayManager.get_instance()._tab_manager_window = None


@pytest.fixture
def tm_window(qtbot):
    w = TabManagerWindow.create_instance()
    w.complete_construction()
    qtbot.addWidget(w)
    w.set_workbench_visible(False, animate=False)
    return w


@pytest.fixture
def add_chat(tm_window, monkeypatch):
    from app.utils.config import Settings

    class Chat(QWidget):
        ai_state_changed = pyqtSignal(str)

    monkeypatch.setattr(Settings.get_instance().ui_workbench_visible, "value", False)
    tm_window.resize(1500, 800)
    tm_window.show()

    def add(name):
        chat = Chat()
        chat._window_id = name
        tm_window.add_window(chat)
        return chat

    return add


def test_fullscreen_toggle(tm_window, add_chat, qtbot):
    add_chat("A")
    tm_window.set_workbench_visible(True, animate=False)
    qtbot.waitUntil(lambda: tm_window._splitter.sizes()[2] > 0)
    left_before = tm_window._splitter.sizes()[0]
    btn = tm_window.titleBar._wb_full_btn
    assert btn.isVisible(), "工作台展开后扩展按钮应可见"
    assert btn.x() < tm_window.titleBar._workbench_btn.x(), "扩展按钮应在工作台开关左侧"

    tm_window.toggle_workbench_fullscreen()
    sizes = tm_window._splitter.sizes()
    assert sizes[1] <= 1, f"对话区应让位，实际 {sizes}"
    assert sizes[2] == sum(sizes) - sizes[0] - sizes[1], f"工作台应吃掉对话区，实际 {sizes}"
    assert abs(sizes[0] - left_before) <= 1, f"左栏宽度不得变化 {left_before}->{sizes[0]}"
    assert btn.text() == "退出全屏"
    assert tm_window.is_workbench_fullscreen()

    tm_window.toggle_workbench_fullscreen()
    sizes = tm_window._splitter.sizes()
    assert sizes[2] <= 834, f"退出后回到常规宽度，实际 {sizes}"
    assert btn.text() == ""
    assert not tm_window.is_workbench_fullscreen()


def test_fullscreen_resets_on_hide(tm_window, add_chat, qtbot):
    add_chat("A")
    tm_window.set_workbench_visible(True, animate=False)
    qtbot.waitUntil(lambda: tm_window._splitter.sizes()[2] > 0)
    tm_window.toggle_workbench_fullscreen()
    assert tm_window.is_workbench_fullscreen()
    tm_window.set_workbench_visible(False, animate=False)
    assert not tm_window.is_workbench_fullscreen()
    assert tm_window._workbench_frame.maximumWidth() == 834
    tm_window.set_workbench_visible(True, animate=False)
    assert tm_window._splitter.sizes()[2] <= 834
