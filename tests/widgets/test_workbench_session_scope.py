# -*- coding: utf-8 -*-
"""工作台会话级上下文与三栏宽度协调（对齐 codefox）

覆盖：
- 工作台展开时主区会低于最小宽 → 先自动折侧栏，关闭工作台恢复侧栏；
- 侧栏重开时工作台借宽保主区，侧栏收起归还借宽；
- 会话关闭/删除清理工作台上下文与 registry 作用域占用。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from PyQt5.QtCore import Qt, pyqtSignal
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


@pytest.mark.parametrize("initially_collapsed", [False, True])
@pytest.mark.parametrize("mode", ["manual", "auto", "hidden"])
def test_promote_draft_keeps_live_workbench_and_card_ownership(tm_window, qtbot, mode, initially_collapsed, monkeypatch):
    """首发只登记草稿。窄窗不重新分配左右栏，手动关闭和自动收起仍按原意执行。"""
    from plugins.foundation.utils.config import Settings
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    monkeypatch.setattr(Settings.get_instance().ui_sidebar_collapsed, "value", initially_collapsed)
    chat = QWidget()
    chat._window_id = "draft-window"
    session = SimpleNamespace(session_id="")
    chat.session_manager = SimpleNamespace(get_current_session=lambda: session)
    tm_window.adopt_draft_window(chat)
    tm_window.resize(960, 800)
    qtbot.wait(150)
    previous_sizes = tm_window._splitter.sizes()
    reg = UIPluginRegistry.get_instance()
    panel = tm_window.workbench_panel
    card = "draft-card"
    reg.register_floating_card("test-draft-card", card, QWidget, "right", title="草稿卡片")
    try:
        tm_window.set_workbench_visible(True, animate=False, auto=mode == "auto")
        reg.toggle_floating_card(card)
        assert panel.current_tab_id() == card
        if mode == "hidden":
            tm_window.set_workbench_visible(False, animate=False)
            qtbot.waitUntil(lambda: tm_window._splitter.sizes()[2] == 0)
        # 补执行一次启动期的延迟恢复，不能覆盖工作台已取得的空间。
        tm_window._apply_restored_panel_width()
        width = tm_window._splitter.sizes()[2]
        collapsed = tm_window._tab_panel._collapsed
        assert collapsed == (initially_collapsed or mode != "hidden")
        assert tm_window.is_workbench_visible() == (mode != "hidden")
        session.session_id = "first-message"
        assert tm_window.promote_draft(chat) == 0
        tm_window._apply_restored_panel_width()
        assert tm_window._sidebar_collapsed_by_scope[session.session_id] is initially_collapsed
        assert chat._window_id not in tm_window._sidebar_collapsed_by_scope
        # 首发前排队的窗口缩放回调即使迟到，也不能拿旧宽度盖掉手动展开。
        tm_window._deferred_resize_complete(previous_sizes)
        qtbot.wait(100)

        assert tm_window.is_workbench_visible() == (mode != "hidden")
        assert tm_window._tab_panel._collapsed == collapsed
        assert abs(tm_window._splitter.sizes()[2] - width) <= 1
        assert panel.current_tab_id() == card
        assert reg._workbench_card_scopes[session.session_id] == {card}
        assert chat._window_id not in reg._workbench_card_scopes
        assert chat._window_id not in panel._scope_tabs
        assert chat._window_id not in tm_window._wb_visible_by_scope
        assert chat._window_id not in tm_window._wb_auto_expanded_by_scope
        assert chat._window_id not in tm_window._wb_tab_by_scope
        if mode == "hidden":
            tm_window.set_workbench_visible(True, animate=False, auto=False)
            assert panel.current_tab_id() == card
        assert tm_window.collapse_workbench_if_auto() == (mode == "auto")
    finally:
        reg.unload_plugin("test-draft-card")


def test_workbench_open_auto_collapses_sidebar_when_main_would_shrink(tm_window, add_chat, qtbot):
    add_chat("A")
    tm_window.resize(1100, 800)
    qtbot.wait(150)
    assert not tm_window._tab_panel._collapsed

    tm_window.set_workbench_visible(True, animate=False)
    assert tm_window.is_workbench_visible()
    assert tm_window._tab_panel._collapsed is True, "主区会低于最小宽时应先自动折侧栏"
    assert tm_window._sidebar_auto_collapsed_by_workbench is True
    assert tm_window._splitter.sizes()[1] >= 450 - 1, "主区不得低于硬下限"

    tm_window.set_workbench_visible(False, animate=False)
    assert tm_window._tab_panel._collapsed is False, "关闭工作台应恢复自动折叠的侧栏"
    assert tm_window._sidebar_auto_collapsed_by_workbench is False


def test_sidebar_reopen_lends_workbench_width(tm_window, add_chat, qtbot):
    add_chat("A")
    tm_window.resize(1100, 800)
    qtbot.wait(150)
    tm_window.set_workbench_visible(True, animate=False)
    assert tm_window._tab_panel._collapsed is True

    # 侧栏手动重开：工作台借宽保主区，不把主区压到硬下限以下
    tm_window._on_sidebar_toggled(False, animate=False)
    sizes = tm_window._splitter.sizes()
    assert tm_window._wb_yielded_width is not None, (
        sizes,
        tm_window._workbench_preferred_width(),
        tm_window.is_workbench_visible(),
        tm_window._saved_panel_frame_width,
    )
    assert sizes[1] >= 450 - 1
    assert sizes[2] < tm_window._workbench_preferred_width()

    # 侧栏收起：借宽归还，工作台恢复首选宽
    tm_window._on_sidebar_toggled(True, animate=False)
    assert tm_window._wb_yielded_width is None
    assert abs(tm_window._splitter.sizes()[2] - tm_window._workbench_preferred_width()) <= 1


def test_auto_expanded_workbench_collapses_when_content_tabs_closed(tm_window, add_chat, qtbot):
    add_chat("A")
    panel = tm_window.workbench_panel
    tm_window.set_workbench_visible(True, animate=False, auto=True)
    panel.open_card_tab("diff-1", "差异", QWidget())
    assert panel.current_tab_id() == "diff-1"
    panel.close_card_tab("diff-1", user=True)
    assert tm_window.is_workbench_visible() is False
    assert tm_window._wb_visible_by_scope.get("A") is False


def test_manual_expanded_workbench_stays_on_start_page(tm_window, add_chat, qtbot):
    add_chat("A")
    panel = tm_window.workbench_panel
    tm_window.set_workbench_visible(True, animate=False, auto=False)
    panel.open_card_tab("diff-1", "差异", QWidget())
    panel.close_card_tab("diff-1", user=True)
    assert tm_window.is_workbench_visible() is True
    assert panel.current_tab_id() in panel._start_tabs


def test_only_start_tab_close_collapses_manually_opened_workbench(tm_window, add_chat, qtbot):
    add_chat("A")
    panel = tm_window.workbench_panel
    tm_window.set_workbench_visible(True, animate=False, auto=False)
    assert tm_window.is_workbench_visible() is True
    assert len(panel._tab_order) == 1 and panel.current_tab_id() in panel._start_tabs

    panel._on_tab_close_requested(panel.current_tab_id())
    assert tm_window.is_workbench_visible() is False
    assert tm_window._wb_visible_by_scope.get("A") is False

    # 再次展开仍有开始页可显示
    tm_window.set_workbench_visible(True, animate=False, auto=False)
    assert tm_window.is_workbench_visible() is True
    assert panel.current_tab_id() in panel._start_tabs


def test_open_workbench_tab_is_auto_and_collapses_on_content_close(tm_window, add_chat, qtbot):
    """点消息卡片文件路径打开文件树预览：自动展开，关闭预览后自动收起。"""
    add_chat("A")
    tm_window.open_workbench_tab("file-tree")
    assert tm_window.is_workbench_visible() is True
    assert tm_window._wb_auto_expanded_by_scope.get("A") is True
    assert tm_window.collapse_workbench_if_auto() is True
    assert tm_window.is_workbench_visible() is False


def test_manual_expanded_ignores_collapse_if_auto(tm_window, add_chat, qtbot):
    add_chat("A")
    tm_window.toggle_workbench()
    assert tm_window.is_workbench_visible() is True
    assert tm_window.collapse_workbench_if_auto() is False
    assert tm_window.is_workbench_visible() is True


def test_auto_expanded_user_switches_to_content_becomes_manual(tm_window, add_chat, qtbot):
    add_chat("A")
    panel = tm_window.workbench_panel
    tm_window.set_workbench_visible(True, animate=False, auto=True)
    panel.open_card_tab("diff-1", "差异", QWidget())
    panel.open_card_tab("diff-2", "差异2", QWidget())
    panel._on_tab_clicked("diff-1")
    panel.close_card_tab("diff-2", user=True)
    panel.close_card_tab("diff-1", user=True)
    assert tm_window.is_workbench_visible() is True
    assert panel.current_tab_id() in panel._start_tabs


def test_drop_scope_state_clears_cards_and_plugin_tabs(qapp):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    reg = UIPluginRegistry.get_instance()
    widget = QWidget()
    reg._tab_card_visibility["s1"] = {"card-a"}
    reg._workbench_card_scopes["s1"] = {"card-a"}
    reg._card_widget_instances.setdefault("win", {})["card-a"] = widget
    reg.drop_scope_state("s1")
    assert "s1" not in reg._tab_card_visibility
    assert "s1" not in reg._workbench_card_scopes
    assert "card-a" not in reg._card_widget_instances["win"]


def test_drop_session_workspace_state_clears_scope_memory(tm_window, add_chat, qtbot):
    chat = add_chat("A")
    current = SimpleNamespace(session_id="A")
    chat.session_manager = SimpleNamespace(get_current_session=lambda: current)
    tm_window._apply_active_window_switch(chat, -1)
    tm_window.set_workbench_visible(True, animate=False)
    tm_window.workbench_panel.set_current_tab_by_id(tm_window.workbench_panel.current_tab_id() or "", user=True)
    assert tm_window._wb_visible_by_scope.get("A") is True

    tm_window._drop_session_workspace_state("A")
    assert "A" not in tm_window._wb_visible_by_scope
    assert "A" not in tm_window._wb_tab_by_scope
    assert "A" not in tm_window._wb_auto_expanded_by_scope
    assert "A" not in tm_window.workbench_panel._scope_tabs


def test_sidebar_collapsed_memory_per_session(tm_window, add_chat, qtbot):
    """左侧边栏折叠态按会话独立记忆：A 折叠不影响 B，切回 A 恢复折叠。"""
    chat = add_chat("A")
    current = SimpleNamespace(session_id="A")
    chat.session_manager = SimpleNamespace(get_current_session=lambda: current)
    tm_window._apply_active_window_switch(chat, -1)
    assert tm_window._tab_panel._collapsed is False
    tm_window._tab_panel._toggle_sidebar()
    qtbot.wait(300)
    assert tm_window._tab_panel._collapsed is True
    assert tm_window._sidebar_collapsed_by_scope["A"] is True
    current.session_id = "B"
    tm_window._apply_active_window_switch(chat, -1)
    assert tm_window._tab_panel._collapsed is False
    current.session_id = "A"
    tm_window._apply_active_window_switch(chat, -1)
    assert tm_window._tab_panel._collapsed is True


def test_double_click_tab_toggles_fullscreen(tm_window, add_chat, qtbot):
    """双击工作台页签：进入撑满，再双击退出撑满（不必点标题栏全屏按钮）。"""
    from PyQt5.QtCore import Qt

    add_chat("A")
    panel = tm_window.workbench_panel
    tm_window.set_workbench_visible(True, animate=False)
    btn = panel._tab_buttons[0]
    qtbot.mouseDClick(btn, Qt.LeftButton)
    assert tm_window.is_workbench_fullscreen() is True
    qtbot.mouseDClick(btn, Qt.LeftButton)
    assert tm_window.is_workbench_fullscreen() is False


@pytest.fixture
def sidebar_pair(tm_window, add_chat, qtbot, monkeypatch):
    from plugins.foundation.utils.config import Settings
    from plugins.qt_frontend.utils.design_tokens import Animations

    monkeypatch.setattr(Settings.get_instance().ui_sidebar_collapsed, "value", False)
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    add_chat("A")
    tm_window.resize(1500, 800)
    qtbot.wait(160)
    assert not tm_window._tab_panel._collapsed
    return tm_window


def test_sidebar_pair_overlapping_clicks_keep_both_targets(sidebar_pair):
    tm = sidebar_pair
    tm.toggle_workbench()
    right = tm._wb_anim
    right.setCurrentTime(40)
    tm.titleBar._sidebar_btn.click()
    left = tm._sidebar_anim
    left.setCurrentTime(left.duration() // 2)
    mid = tm._splitter.sizes()[0]
    right.setCurrentTime(85)
    assert tm._splitter.sizes()[0] == mid
    left.setCurrentTime(left.duration())
    assert tm.get_current_window()._suppress_resize_preview
    right.setCurrentTime(right.duration())
    assert tm._tab_panel._collapsed
    assert tm._splitter.sizes()[0] == tm._sidebar_anim_target_width
    assert tm._splitter.sizes()[2] == tm._workbench_preferred_width()
    assert not tm.get_current_window()._suppress_resize_preview


def test_sidebar_pair_drag_interrupts_left_animation(sidebar_pair, qtbot):
    tm = sidebar_pair
    tm.titleBar._sidebar_btn.click()
    anim = tm._sidebar_anim
    anim.setCurrentTime(anim.duration() // 3)
    handle = tm._splitter_left_handle
    qtbot.mousePress(handle, Qt.LeftButton)
    try:
        tm._splitter.moveSplitter(360, 1)
        assert anim.state() == anim.Stopped
        assert not tm._tab_panel._animating
    finally:
        qtbot.mouseRelease(handle, Qt.LeftButton)
    assert not tm._tab_panel._collapsed
    assert tm._sidebar_collapsed_by_scope["A"] is False
    tm._apply_restored_panel_width()
    assert tm._splitter.sizes()[0] == 360


def test_sidebar_pair_very_narrow_reopen_and_return(sidebar_pair, qtbot):
    tm = sidebar_pair
    tm.resize(950, 800)
    qtbot.wait(160)
    tm.set_workbench_visible(True, animate=False, auto=False)
    assert tm._tab_panel._collapsed
    tm.titleBar._sidebar_btn.click()
    tm._sidebar_anim.setCurrentTime(tm._sidebar_anim.duration())
    assert not tm.is_workbench_visible(), tm._splitter.sizes()
    assert tm._wb_visible_by_scope["A"]
    assert tm._splitter.sizes()[1] >= 450
    tm.titleBar._sidebar_btn.click()
    qtbot.waitUntil(tm.is_workbench_visible, timeout=1000)
    assert tm._tab_panel._collapsed


def test_sidebar_pair_auto_fold_restores_on_growth(sidebar_pair, qtbot):
    tm = sidebar_pair
    tm.resize(1100, 800)
    qtbot.wait(160)
    tm.set_workbench_visible(True, animate=False, auto=False)
    assert tm._tab_panel._collapsed
    tm.resize(1500, 800)
    qtbot.waitUntil(lambda: not tm._tab_panel._collapsed and not tm._tab_panel._animating, timeout=1200)
    assert tm._splitter.sizes()[2] == tm._workbench_preferred_width()
    assert not tm._sidebar_auto_collapsed_by_workbench


def test_sidebar_pair_double_click_after_preview(sidebar_pair, qtbot):
    tm = sidebar_pair
    tm._wb_preview_enter()
    tm.titleBar._workbench_btn.click()
    tm._wb_anim.setCurrentTime(tm._wb_anim.duration())
    handle = tm._splitter.handle(2)
    qtbot.mouseDClick(handle, Qt.LeftButton)
    assert not tm.is_workbench_visible()
    assert tm._wb_visible_by_scope["A"] is False
    assert not tm._tab_panel._collapsed
    assert not tm._wb_collapsed_by_squeeze


def test_sidebar_pair_startup_replay_preserves_both_widths(sidebar_pair):
    tm = sidebar_pair
    tm.set_workbench_visible(True, animate=False)
    tm._splitter.moveSplitter(368, 1)
    tm._on_splitter_idle()
    before = tm._splitter.sizes()
    tm._apply_restored_panel_width()
    assert tm._splitter.sizes() == before


def test_sidebar_pair_borrows_and_returns_width_in_motion(sidebar_pair, qtbot):
    tm = sidebar_pair
    tm.resize(1100, 800)
    qtbot.wait(160)
    tm.set_workbench_visible(True, animate=False)
    initial = tm._splitter.sizes()[2]
    tm.titleBar._sidebar_btn.click()
    anim = tm._sidebar_anim
    anim.setCurrentTime(anim.duration() // 2)
    mid = tm._splitter.sizes()
    anim.setCurrentTime(anim.duration())
    end = tm._splitter.sizes()
    assert initial > mid[2] > end[2], (initial, mid, end)
    assert min(mid[1], end[1]) >= 450
    tm.titleBar._sidebar_btn.click()
    anim.setCurrentTime(anim.duration() // 2)
    assert end[2] < tm._splitter.sizes()[2] < initial
    anim.setCurrentTime(anim.duration())
    assert tm._splitter.sizes()[2] == initial
    assert tm._wb_yielded_width is None


def test_sidebar_pair_right_open_during_left_reveal(sidebar_pair, qtbot):
    tm = sidebar_pair
    tm.resize(950, 800)
    qtbot.wait(160)
    tm.titleBar._sidebar_btn.click()
    left = tm._sidebar_anim
    left.setCurrentTime(left.duration())
    tm.titleBar._sidebar_btn.click()
    left.setCurrentTime(left.duration() // 3)
    tm.titleBar._workbench_btn.click()
    if left.state() == left.Running:
        left.setCurrentTime(left.duration())
    tm._wb_anim.setCurrentTime(tm._wb_anim.duration())
    assert tm._tab_panel._collapsed and tm.is_workbench_visible(), tm._splitter.sizes()
    assert tm._splitter.sizes()[1] >= 450
    tm.set_workbench_visible(False, animate=False)
    assert not tm._tab_panel._collapsed


def test_sidebar_pair_switch_then_immediate_click(sidebar_pair, qtbot):
    tm = sidebar_pair
    chat = tm.get_current_window()
    session = SimpleNamespace(session_id="B")
    chat.session_manager = SimpleNamespace(get_current_session=lambda: session)
    tm._apply_active_window_switch(chat, -1)
    tm.titleBar._sidebar_btn.click()
    tm._sidebar_anim.setCurrentTime(tm._sidebar_anim.duration())
    qtbot.wait(30)
    assert tm._sidebar_collapsed_by_scope["B"]
    assert tm._tab_panel._collapsed
