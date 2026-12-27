# -*- coding: utf-8 -*-
"""工作台撑满/退出撑满（标题栏扩展按钮）：几何与状态复位"""
from __future__ import annotations

import pytest
from PyQt5.QtCore import pyqtSignal
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow


@pytest.fixture(autouse=True)
def _reset_tab_manager_singleton():
    from plugins.qt_frontend.tray_manager import TrayManager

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
    from plugins.foundation.utils.config import Settings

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
    assert sizes[1] > 1, f"退出后对话区必须恢复宽度，实际 {sizes}"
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


def test_fullscreen_survives_tab_switch(tm_window, add_chat, qtbot):
    """撑满期间切会话不得把工作台落位回常规宽度，退出后对话区必须回来"""
    from types import SimpleNamespace

    chat = add_chat("A")
    current = SimpleNamespace(session_id="A")
    chat.session_manager = SimpleNamespace(get_current_session=lambda: current)
    tm_window._wb_visible_by_scope["A"] = True
    tm_window._wb_visible_by_scope["B"] = True
    tm_window._apply_active_window_switch(chat, -1)
    qtbot.waitUntil(tm_window.is_workbench_visible)
    tm_window.set_workbench_fullscreen(True)
    assert tm_window._splitter.sizes()[1] <= 1

    current.session_id = "B"
    tm_window._apply_active_window_switch(chat, -1)
    qtbot.wait(50)
    current.session_id = "A"
    tm_window._apply_active_window_switch(chat, -1)
    qtbot.wait(50)
    sizes = tm_window._splitter.sizes()
    assert tm_window.is_workbench_fullscreen(), "切会话不应退出撑满"
    assert sizes[1] <= 1, f"切会话后应保持撑满，实际 {sizes}"

    tm_window.set_workbench_fullscreen(False)
    sizes = tm_window._splitter.sizes()
    assert sizes[1] > 1, f"退出撑满后对话区必须恢复宽度，实际 {sizes}"
    assert sizes[2] <= 834, f"退出后工作台回到常规宽度，实际 {sizes}"
    assert tm_window._splitter.sizes()[2] <= 834


def test_auto_close_after_double_click_fullscreen(tm_window, add_chat, qtbot):
    """自动展开的工作台：双击页签进入撑满后关闭最后一个内容页签仍自动收起"""
    add_chat("A")
    tm_window.set_workbench_visible(True, animate=False, auto=True)
    panel = tm_window.workbench_panel
    panel.open_card_tab("card-1", "测试卡", QWidget(), activate=True)
    # 双击页签：第一次按下先触发 clicked，再触发 double_clicked 切换撑满
    panel._on_tab_clicked("card-1")
    panel._on_tab_double_clicked("card-1")
    assert tm_window.is_workbench_fullscreen()
    panel.close_card_tab("card-1", user=True)
    assert not tm_window.is_workbench_visible(), "关闭最后一个内容页签应自动收起工作台"


def test_fullscreen_refills_after_window_state_resize(tm_window, add_chat, qtbot):
    """撑满态下窗口最大化/还原（状态切换 guard 期间 resize）后工作台必须重新填满右侧"""
    add_chat("A")
    tm_window.set_workbench_visible(True, animate=False)
    qtbot.waitUntil(lambda: tm_window._splitter.sizes()[2] > 0)
    tm_window.set_workbench_fullscreen(True)
    assert tm_window.is_workbench_fullscreen()
    assert tm_window._splitter.sizes()[1] <= 1

    # 模拟系统最大化：状态切换期（guard 活跃）的 resize 走 guard 分支，
    # 该分支不启动 _resize_timer，_deferred_resize_complete 不会兜底重算。
    tm_window._begin_window_state_guard()
    tm_window.resize(1920, 1000)
    sizes = tm_window._splitter.sizes()
    assert sizes[1] <= 1, f"最大化后对话区应仍为 0，实际 {sizes}"
    assert sizes[2] == sum(sizes) - sizes[0] - sizes[1], f"工作台应填满右侧，实际 {sizes}"
