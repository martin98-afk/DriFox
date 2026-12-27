# -*- coding: utf-8 -*-
"""右侧工作台头部：tab 栏与右上窗口按钮同排、避让按钮、双击页签切撑满。

- 工作台 tab 栏贴窗口顶行（第一行），不再被标题栏高度推成第二行；
- tab 栏内容右侧留白避开悬浮的右上按钮组（含撑满后变宽的「退出全屏」）；
- 双击 tab 标签 = 切换全屏右侧边栏，不触发窗口最大化；tab 行空白与标题栏其余区域仍双击最大化。
"""
from __future__ import annotations

import sys

import pytest
from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QWidget


@pytest.fixture(autouse=True)
def _reset_tab_manager_singleton():
    from plugins.qt_frontend.tray_manager import TrayManager
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    TabManagerWindow._instance = None
    TrayManager.get_instance()._tab_manager_window = None
    yield
    TabManagerWindow._instance = None
    TrayManager.get_instance()._tab_manager_window = None


@pytest.fixture
def tm_window(qtbot):
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    w = TabManagerWindow.create_instance()
    w.complete_construction()
    qtbot.addWidget(w)
    w.set_workbench_visible(False, animate=False)
    w.resize(1500, 800)
    w.show()
    w.add_window(QWidget())
    w.set_workbench_visible(True, animate=False)
    qtbot.waitUntil(lambda: w._splitter.sizes()[2] > 0)
    return w


def _rect_in(widget, win):
    p = widget.mapTo(win, QPoint(0, 0))
    return p.x(), p.y(), widget.width(), widget.height()


def test_tab_bar_sits_on_same_row_as_right_sidebar_button(tm_window, qtbot):
    w = tm_window
    tb = w.titleBar
    panel = w.workbench_panel
    host = panel._tab_bar_host
    qtbot.wait(30)

    tx, ty, tw, th = _rect_in(panel._tab_buttons[0], w)
    bx, by, bw, bh = _rect_in(tb._workbench_btn, w)
    fx, fy, fw, fh = _rect_in(tb._wb_full_btn, w)
    assert ty == by == fy, (ty, by, fy)
    assert th == bh == fh, (th, bh, fh)
    assert 0 <= ty < tb.height()
    assert host.mapTo(w, QPoint(0, 0)).y() == 0, "工作台 tab 栏应贴窗口顶行"


def test_tab_bar_content_reserves_room_for_window_buttons(tm_window, qtbot):
    w = tm_window
    tb = w.titleBar
    host = w.workbench_panel._tab_bar_host
    qtbot.wait(30)

    def content_right():
        margin = host.layout().contentsMargins().right()
        return host.mapTo(w, QPoint(host.width() - margin, 0)).x()

    assert content_right() <= tb._wb_full_btn.mapTo(w, QPoint(0, 0)).x(), "页签内容不得延伸到右上按钮下方"

    # 撑满后「退出全屏」按钮变宽，右侧留白同步重算
    margin_before = host.layout().contentsMargins().right()
    w.toggle_workbench_fullscreen()
    qtbot.wait(30)
    assert w.is_workbench_fullscreen()
    assert host.layout().contentsMargins().right() > margin_before
    assert content_right() <= tb._wb_full_btn.mapTo(w, QPoint(0, 0)).x()


def test_double_click_workbench_tab_toggles_fullscreen_not_window_maximize(tm_window, qtbot):
    w = tm_window
    tab = w.workbench_panel._tab_buttons[0]
    assert not w.is_workbench_fullscreen()

    QTest.mouseDClick(tab, Qt.LeftButton, Qt.NoModifier, tab.rect().center())
    qtbot.wait(30)
    assert w.is_workbench_fullscreen(), "双击工作台页签标签应切到全屏右侧边栏"
    assert not w.isMaximized(), "双击页签不得触发窗口最大化"


def test_double_click_tab_row_blank_is_not_tab_label(tm_window, qtbot):
    """双击 tab 行空白不切全屏：仍按标题栏双击 → 窗口最大化。"""
    w = tm_window
    host = w.workbench_panel._tab_bar_host
    blank = QPoint(host.width() - 16, host.height() // 2)
    QTest.mouseDClick(host, Qt.LeftButton, Qt.NoModifier, blank)
    qtbot.wait(30)
    assert not w.is_workbench_fullscreen(), "空白区双击不应切全屏右侧边栏"
    assert w.isMaximized(), "tab 行空白处双击应按标题栏双击 → 窗口最大化"


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS 标题栏浮层布局")
def test_double_click_title_bar_still_maximizes(tm_window, qtbot):
    w = tm_window
    tb = w.titleBar
    brand = tb._titlebar_brand
    x = (brand.geometry().right() + tb._sidebar_btn.x()) // 2
    QTest.mouseDClick(tb, Qt.LeftButton, Qt.NoModifier, QPoint(max(1, x), tb.height() // 2))
    qtbot.wait(30)
    assert w.isMaximized(), "标题栏其余区域双击仍应最大化窗口（仅 tab 区被替换）"


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS 顶行品牌")
def test_brand_tracks_last_resize_without_waiting_for_hover_sync(tm_window, qtbot):
    bar = tm_window.titleBar
    tm_window._splitter.setSizes(tm_window._splitter_sizes_with_left(285))
    qtbot.waitUntil(lambda: bar._tab_container.width() > 100)
    limit = bar._titlebar_brand_min_width()
    # 页签行先布局，标题栏最后才拿到终点宽度。此时已没有后续动画帧。
    bar.resize(limit - 1, bar.height())
    bar._fit_sidebar_pages()
    assert not bar._titlebar_brand.isVisible()
    bar.resize(limit, bar.height())
    assert bar._titlebar_brand.isVisible()
    bar.resize(limit - 1, bar.height())
    assert not bar._titlebar_brand.isVisible()


def test_restoring_workbench_keeps_user_sidebar_width(tm_window, qtbot):
    """延迟复检时，能容下最小工作台但容不下记忆宽度，左栏不能再次被收起。"""
    from plugins.qt_frontend.widgets.tab_manager_window import _MIN_CHAT_WIDTH
    from plugins.qt_frontend.widgets.workbench_panel import PANEL_WIDTH_MIN

    w = tm_window
    w._collapse_workbench_by_squeeze()
    w.resize(1100, 720)
    w._splitter.setSizes(w._splitter_sizes_with_left(250))
    w._saved_panel_frame_width = 250
    w._wb_width_memory = 530
    available = sum(w._splitter.sizes()) - 250 - _MIN_CHAT_WIDTH
    assert PANEL_WIDTH_MIN + 14 <= available < 530 and not w._tab_panel._collapsed
    w._post_expand_squeeze_check()
    qtbot.waitUntil(lambda: w._wb_anim is None or w._wb_anim.state() != w._wb_anim.Running)
    assert w.is_workbench_visible()
    assert not w._tab_panel._collapsed
    left, chat, workbench = w._splitter.sizes()
    assert left == 250 and chat >= _MIN_CHAT_WIDTH and workbench <= available
    assert w._workbench_preferred_width() == 530
