# -*- coding: utf-8 -*-
"""工作台撑满/退出撑满（标题栏扩展按钮）：几何与状态复位"""
from __future__ import annotations

import pytest
from PyQt5.QtCore import QPoint, Qt, pyqtSignal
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
    assert tm_window._chat_frame.isHidden()
    assert tm_window._splitter.handle(1).isHidden()
    assert sizes[1] == 0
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


def test_narrow_fullscreen_keeps_selected_tab_and_close_visible(tm_window, add_chat, qtbot):
    from plugins.qt_frontend.widgets.workbench_panel import TAB_MAX_WIDTH

    tm = tm_window
    chat = add_chat("A")
    chat.setWindowTitle("排查 MCP 插件加载问题并更新说明")
    panel = tm.workbench_panel
    tm.set_workbench_visible(True, animate=False)
    qtbot.waitUntil(lambda: panel.isVisible() and not tm._resize_blocking)
    tm._on_sidebar_toggled(False, animate=False)
    tm.set_workbench_fullscreen(True)
    panel.open_card_tab("build", "build.py", QWidget(), activate=True)
    tm.resize(735, 720)
    qtbot.waitUntil(lambda: not tm._resize_blocking and panel._tab_bar_host.width() < 500)
    exit_button = tm.titleBar._wb_full_btn
    assert exit_button.isVisible() and not exit_button.text()
    assert exit_button.accessibleName() == "退出全屏"
    assert panel._more_tabs_button.isHidden()
    build = panel._tab_buttons[panel.current_tab()]
    assert build._label.width() >= build._label.sizeHint().width()

    def check_selected():
        button = panel._tab_buttons[panel.current_tab()]
        viewport = panel._tab_scroll.viewport()
        assert button._close_btn.isVisible()
        assert viewport.rect().contains(button.rect().translated(button.mapTo(viewport, QPoint())))
        assert button.rect().contains(button._close_btn.geometry())

    check_selected()
    for i in range(5):
        panel.open_card_tab(f"file-{i}", f"工作台页签布局与测试记录-{i}.md", QWidget(), activate=True)
    qtbot.waitUntil(panel._more_tabs_button.isVisible)
    for key in ("file-4", "file-1", "build"):
        panel.set_current_tab_by_id(key)
        qtbot.waitUntil(lambda: not panel._tab_scroll_timer.isActive())
        check_selected()
        assert panel._tab_buttons[panel.current_tab()].width() == panel._tab_scroll.viewport().width()
    assert build._label.width() >= build._label.sizeHint().width()
    tm.resize(1080, 720)
    qtbot.waitUntil(lambda: not tm._resize_blocking and panel._more_tabs_button.isVisible())
    panel.set_current_tab_by_id("file-3")
    qtbot.waitUntil(lambda: not panel._tab_scroll_timer.isActive())
    check_selected()
    selected = panel._tab_buttons[panel.current_tab()]
    gap = panel._tab_bar_layout.spacing()
    step = selected.width() + gap
    assert (panel._tab_scroll.viewport().width() + gap) % step == 0
    assert panel._tab_scroll.horizontalScrollBar().value() % step == 0
    assert selected._label.text().endswith(".md") and selected._label.text() != selected.toolTip()
    tm.resize(735, 720)
    qtbot.waitUntil(lambda: not tm._resize_blocking and not exit_button.text())
    check_selected()
    qtbot.mouseClick(panel._chat_tab, Qt.LeftButton)
    qtbot.waitUntil(chat.isVisible)
    assert tm.is_workbench_fullscreen() and not exit_button.text()
    tm.resize(1500, 800)
    qtbot.waitUntil(lambda: exit_button.text() == "退出全屏" and not tm._resize_blocking)
    assert panel._more_tabs_button.isHidden()
    qtbot.mouseClick(build, Qt.LeftButton)
    assert tm.is_workbench_fullscreen() and panel.isVisible()
    tm.resize(735, 720)
    qtbot.waitUntil(lambda: not tm._resize_blocking and not exit_button.text())
    check_selected()
    qtbot.mouseClick(exit_button, Qt.LeftButton)
    assert not tm.is_workbench_fullscreen()
    assert all(button.minimumWidth() == 0 and button.maximumWidth() == TAB_MAX_WIDTH for button in panel._tab_buttons)


def test_fullscreen_chat_tab_tracks_view_and_returns_to_chat(tm_window, add_chat, qtbot):
    chat = add_chat("A")
    chat.setWindowTitle("整理发布记录")
    chat._ai_state = "thinking"
    tm_window.set_workbench_visible(True, animate=False)
    panel = tm_window.workbench_panel
    tab = panel._chat_tab
    assert tab.isHidden()
    tm_window.set_workbench_fullscreen(True)
    qtbot.waitUntil(tab.isVisible)
    assert tab._label.text() == "整理发布记录"
    assert "思考中" in tab.toolTip()
    assert tab.geometry().right() < panel._tab_scroll.x()
    assert tab not in panel._tab_buttons

    icons = []
    for state in ("thinking", "streaming", "question", "error", "queued", "idle"):
        chat._ai_state = state
        chat.ai_state_changed.emit(state)
        image = tab._icon_label.pixmap().toImage()
        assert not image.isNull() and image not in icons
        icons.append(image)

    title = "更新后的会话标题" * 10
    chat.setWindowTitle(title)
    assert title in tab.toolTip()
    for i in range(12):
        panel.open_card_tab(f"card-{i}", f"工作台页面 {i}", QWidget(), activate=True)
    qtbot.waitUntil(lambda: panel._tab_scroll.horizontalScrollBar().value() > 0)
    assert tab.isVisible() and tab.geometry().right() < panel._tab_scroll.x()
    host = panel._tab_bar_host
    assert panel._more_tabs_button.geometry().right() < host.width() - host.layout().contentsMargins().right()
    scroll = panel._tab_scroll.horizontalScrollBar()
    scroll.setValue(0)
    chat._ai_state = "streaming"
    chat.ai_state_changed.emit(chat._ai_state)
    assert scroll.value() == 0
    arrow = panel._chat_exit_button
    assert tab.geometry().right() < arrow.x() < panel._tab_scroll.x()
    qtbot.mouseClick(tab, Qt.LeftButton)
    qtbot.wait(40)
    assert tm_window.is_workbench_fullscreen() and tab.isVisible()
    assert chat.isVisible() and tm_window._workbench_frame.isHidden()
    assert not panel._stack.isVisible()
    assert tab._active and not any(b._active for b in panel._tab_buttons)
    assert not panel._indicator_ctl.indicator.isVisible()
    assert panel.current_tab_id() == "card-11"
    assert arrow.isVisible()
    qtbot.mouseDClick(tab, Qt.LeftButton)
    assert tm_window.is_workbench_fullscreen() and not tm_window.isMaximized()
    qtbot.mouseClick(panel._tab_buttons[0], Qt.LeftButton)
    qtbot.wait(40)
    assert tm_window.is_workbench_fullscreen() and tm_window._chat_frame.isHidden()
    assert not tab._active and panel._tab_buttons[0]._active
    assert panel._stack.currentWidget().isVisible()
    assert panel.current_tab_id() == "card-0"
    qtbot.mouseClick(arrow, Qt.LeftButton)
    assert not tm_window.is_workbench_fullscreen() and tab.isHidden() and arrow.isHidden()
    assert tm_window._splitter.sizes()[1] > 1
    assert panel.current_tab_id() == "card-0"


@pytest.mark.parametrize("animate", [True, False])
def test_fullscreen_keeps_chat_closed_on_sidebar_toggle(tm_window, add_chat, qtbot, monkeypatch, animate):
    from plugins.qt_frontend.widgets.tab_manager_window import Animations

    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: True))
    add_chat("A")
    tm_window.set_workbench_visible(True, animate=False)
    qtbot.waitUntil(lambda: tm_window._splitter.sizes()[2] > 0)
    tm_window.resize(1500, 800)
    tm_window._on_sidebar_toggled(False, animate=False)
    tm_window.set_workbench_fullscreen(True)
    splitter = tm_window._splitter
    left, _, wb = splitter.sizes()
    assert left > 100
    for collapsed in (True, False):
        tm_window._on_sidebar_toggled(collapsed, animate=animate)
        if animate:
            anim = tm_window._sidebar_anim
            anim.setCurrentTime(anim.duration() // 2)
            assert splitter.sizes()[1] <= 1, splitter.sizes()
            anim.setCurrentTime(anim.duration())
        sizes = splitter.sizes()
        assert tm_window.is_workbench_fullscreen()
        assert sizes[1] <= 1, sizes
        if collapsed:
            assert sizes[0] < left and sizes[2] > wb, sizes
            button = tm_window.titleBar._sidebar_btn
            tab = tm_window.workbench_panel._chat_tab
            assert tab.mapToGlobal(tab.rect().topLeft()).x() > button.mapToGlobal(button.rect().topRight()).x()
        else:
            assert sizes[0] == left and sizes[2] == wb, sizes

    tm_window.set_workbench_fullscreen(False)
    assert splitter.sizes()[1] > 1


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
    assert tm_window.workbench_panel._chat_tab.isHidden()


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

    from plugins.session_events.activity import ActivityRow, ActivityState

    tab = tm_window.workbench_panel._chat_tab
    assert "新对话" in tab.toolTip()
    row = ActivityRow(session_id="B", state=ActivityState.WAITING_ANSWER)
    tm_window._on_activity_changed_ui("B", row)
    assert "空闲" in tab.toolTip()
    current.session_id = "B"
    tm_window._apply_active_window_switch(chat, -1)
    qtbot.wait(50)
    assert "待确认" in tab.toolTip()
    tm_window._on_activity_changed_ui("B", None)
    assert "空闲" in tab.toolTip()
    chat.setWindowTitle("另一条会话")
    current.session_id = "A"
    chat.setWindowTitle("回到会话 A")
    tm_window._apply_active_window_switch(chat, -1)
    qtbot.wait(50)
    assert "回到会话 A" in tab.toolTip()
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


@pytest.mark.parametrize("show_chat", [False, True])
def test_fullscreen_sidebar_drag_does_not_change_split_width(tm_window, add_chat, qtbot, show_chat):
    chat = add_chat("A")
    tm = tm_window
    tm.set_workbench_visible(True, animate=False)
    panel = tm.workbench_panel
    splitter = tm._splitter
    tm.resize(1500, 800)
    tm._on_sidebar_toggled(False, animate=False)
    assert splitter.sizes()[0] > 160
    splitter.moveSplitter(splitter.width() - 425, 2)
    original_width = splitter.sizes()[2]
    tm.set_workbench_fullscreen(True)
    if show_chat:
        qtbot.mouseClick(panel._chat_tab, Qt.LeftButton)
    index = 1 if show_chat else 2
    assert splitter.handle(index).isVisible() and splitter.handle(3 - index).isHidden()
    left = splitter.sizes()[0]
    splitter.moveSplitter(left + 40, index)
    tm._on_splitter_idle()
    assert tm.is_workbench_fullscreen()
    assert chat.isVisible() == show_chat
    assert splitter.sizes()[0] == left + 40
    assert splitter.widget(index).width() == splitter.width() - splitter.handleWidth() - left - 40
    qtbot.mouseClick(panel._chat_exit_button, Qt.LeftButton)
    assert splitter.sizes()[2] == original_width
    assert splitter.sizes()[0] == left + 40
    assert chat.isVisible() and panel.isVisible()


def test_fullscreen_chat_background_tabs_and_hide(tm_window, add_chat, qtbot):
    chat = add_chat("A")
    tm = tm_window
    panel = tm.workbench_panel
    tm.set_workbench_fullscreen(True)
    panel.open_card_tab("one", "第一页", QWidget())
    panel.open_card_tab("two", "第二页", QWidget())
    qtbot.mouseClick(panel._chat_tab, Qt.LeftButton)
    panel.close_card_tab("two", user=True)
    tm.resize(1080, 740)
    tm._on_sidebar_toggled(True, animate=False)
    qtbot.waitUntil(lambda: not tm._resize_blocking)
    assert chat.isVisible() and panel._chat_tab._active and tm.is_workbench_fullscreen()
    assert panel._chat_exit_button.isVisible() and panel.is_panel_visible()
    assert panel._indicator_ctl.indicator.isHidden()
    qtbot.mouseClick(panel._new_tab_button, Qt.LeftButton)
    assert tm.is_workbench_fullscreen() and panel.current_tab_id() == panel.start_tab_id()
    assert panel._stack.isVisible() and not chat.isVisible()
    qtbot.mouseClick(panel._chat_tab, Qt.LeftButton)
    tm.set_workbench_visible(False, animate=True)
    assert chat.isVisible() and not tm.is_workbench_fullscreen()
    assert panel._tab_bar_host.parentWidget() is panel
    assert not panel._tab_bar_host.isVisible()
    tm.set_workbench_visible(True, animate=False)
    assert panel._tab_bar_host.isVisible() and panel._chat_exit_button.isHidden()
