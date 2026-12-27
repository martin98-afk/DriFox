# -*- coding: utf-8 -*-
"""回归：install_fast_wheel 换原生条后 policy setter 必须恢复原生语义。

安装滚轮处理器后，Qt 原生滚动条策略仍应生效。
"""

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QLabel, QScrollBar

from plugins.qt_frontend.qt import ScrollArea

from plugins.qt_frontend.utils.scroll_tuning import install_fast_wheel


def _make_area(qtbot) -> ScrollArea:
    area = ScrollArea()
    area.setWidgetResizable(True)
    qtbot.addWidget(area)
    inner = QLabel("x" * 200)
    inner.setFixedHeight(600)
    area.setWidget(inner)
    # 复现调用点顺序：先装 fast wheel（换原生条），再设策略（曾走劫持版）
    assert install_fast_wheel(area) is True
    area.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
    area.resize(200, 200)
    area.show()
    return area


def test_policy_setter_not_hijacked_after_native_bar_swap(qtbot):
    """劫持存在时 policy() 恒读出 AlwaysOff（劫持内部强制写入），修复后应如实反映调用点的 AsNeeded。"""
    area = _make_area(qtbot)
    assert area.verticalScrollBarPolicy() == Qt.ScrollBarAsNeeded


def test_native_bar_visible_when_content_overflow(qtbot):
    """内容超高 + AsNeeded：换条后的原生滚动条必须实际可见（bug 症状本体）。"""
    area = _make_area(qtbot)
    vbar = area.verticalScrollBar()
    assert isinstance(vbar, QScrollBar)  # 已是原生条
    assert vbar.maximum() > 0  # 内容确实超高
    assert vbar.isVisible()


def test_policy_setter_controls_native_bar(qtbot):
    """policy setter 直接作用于原生条本身：AlwaysOff → 隐藏。"""
    area = _make_area(qtbot)
    assert area.verticalScrollBar().isVisible()
    area.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    assert not area.verticalScrollBar().isVisible()


def test_sidebar_scrollbar_policies(qtbot):
    """插件已移入独立的网格弹窗。网格、项目树和会话列表都只允许纵向按需滚动。"""
    from unittest.mock import patch

    with patch("plugins.integrations.sync.config_sync.ConfigSyncService.resume_if_bound"):
        from plugins.qt_frontend.widgets.tab_panel import TabPanel

        p = TabPanel()
    qtbot.addWidget(p)
    from PyQt5.QtWidgets import QScrollArea

    from plugins.qt_frontend.widgets.tab_panel import _PluginGridMenu

    items = [(None, f"插件 {i}", i) for i in range(24)]
    grid = _PluginGridMenu(p._custom_plugin_row, items, lambda *_: None, lambda: None, max_height=240)
    grid_scroll = grid.findChild(QScrollArea)
    assert grid_scroll is not None
    assert grid_scroll.widget().layout().count() == len(items)
    assert grid_scroll.widget().minimumSizeHint().height() > grid_scroll.height()
    for area in (grid_scroll, p._scroll_area, p._tree_scroll):
        assert area.verticalScrollBarPolicy() == Qt.ScrollBarAsNeeded
        assert area.horizontalScrollBarPolicy() == Qt.ScrollBarAlwaysOff
        assert not area.horizontalScrollBar().isVisible()
