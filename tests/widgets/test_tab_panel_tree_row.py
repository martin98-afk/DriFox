# -*- coding: utf-8 -*-
"""树行化回归（v2 两行式）：已打开对话页在树模式下并入树内行体系

覆盖：
- 树模式重建：行高 44 / 无图标 / 标题 12px / 副行可见 / margins (8,5,6,5)
- 切回列表：完整复位（恢复平台行高 / 图标恢复 / 13px / 副行隐藏 / margins 还原）
- 选中渲染：主题色背景及左侧标记
- 关闭钮 / 图钉：hover 显 → 移出隐（置顶态常显）
- set_tree_row 幂等
"""

from unittest.mock import patch

import pytest
from PyQt5.QtCore import QEvent

from plugins.qt_frontend.utils.design_tokens import scale_font_size
from plugins.qt_frontend.widgets.tab_panel import PANEL_MODE_LIST, PANEL_MODE_TREE, TabPanel, TreeNodeSpec
from plugins.qt_frontend.widgets.workspace_tree import _SCROLLBAR_RESERVE, KIND_PROJECT, KIND_WIDGET, tree_content_left


@pytest.fixture
def panel(qtbot):
    with patch("plugins.integrations.sync.config_sync.ConfigSyncService.resume_if_bound"):
        p = TabPanel()
    # 固定列表模式：TabPanel 会恢复上次持久化模式（本地存了 tree 会误判）
    p.set_mode(PANEL_MODE_LIST, persist=False)
    qtbot.addWidget(p)
    return p


def _add_tab(panel):
    idx = panel.add_tab("对话 A", project_initials="DF", project_color="#22c55e")
    return panel._items[idx]


def _tree_specs_with(item):
    """构造含该 TabItem 的最小树节点序列（v2：项目直挂会话，无工作树层）"""
    return [
        TreeNodeSpec(key="project:Demo", kind=KIND_PROJECT, title="Demo", is_project=True, expanded_by_default=True),
        TreeNodeSpec(
            key="tab:0",
            kind=KIND_WIDGET,
            title="",
            indent=14,
            widget=item,
            record={"session_id": "s1", "preview": "测试预览"},
            subtitle="测试预览",
            subtitle_time="刚刚",
        ),
    ]


def _switch_to_tree(panel, item):
    with (
        patch.object(panel, "_warn_tree_mode_in_dev"),
        patch.object(panel, "_collect_tree_specs", return_value=_tree_specs_with(item)),
    ):
        panel.set_mode(PANEL_MODE_TREE, persist=False)


def test_tree_mode_marks_item_as_tree_row(panel):
    """树模式重建：行高 44 / 图标隐藏 / 12px / 副行可见 / 缩进对齐引导线"""
    item = _add_tab(panel)
    _switch_to_tree(panel, item)
    assert item._tree_row is True
    # 未 show 的 widget .height() 不即时更新，断 min/max 分档
    assert item.minimumHeight() == 44 and item.maximumHeight() == 44
    assert item._icon_widget.isHidden() is True
    # 字号断 stylesheet（font().pointSize() 会被 stylesheet 合成字体置 -1）
    assert f"font-size: {scale_font_size(12)}px" in item._title_label.styleSheet()
    # 内容左缘 = 引导线 x + 间距；右缘留出浮层滚动条避让位（否则时间文字被压）
    assert item.layout().getContentsMargins() == (tree_content_left(), 5, _SCROLLBAR_RESERVE, 5)
    assert item._sub_row.isHidden() is False


def test_tree_mode_syncs_subtitle(panel):
    """树模式副行文本按 spec 同步（左段预览 + 右段时间分居两侧）"""
    item = _add_tab(panel)
    _switch_to_tree(panel, item)
    assert item._sub_label.text() == "测试预览"
    assert item._sub_time.text() == "刚刚"


def test_switch_back_to_list_resets_tree_row(panel):
    """切回列表：完整复位（行高/图标/字号/副行/margins）"""
    item = _add_tab(panel)
    height = item.minimumHeight()
    margins = item.layout().getContentsMargins()
    _switch_to_tree(panel, item)
    panel.set_mode(PANEL_MODE_LIST, persist=False)
    assert item._tree_row is False
    assert item.minimumHeight() == item.maximumHeight() == height
    assert item._icon_widget.isHidden() is False
    assert f"font-size: {scale_font_size(13)}px" in item._title_label.styleSheet()
    assert item.layout().getContentsMargins() == margins
    assert item._sub_row.isHidden() is True


def test_tree_row_selected_paints_tint(panel, monkeypatch):
    """验证主题色、12% 选中背景与左侧实色标记。"""
    from PyQt5.QtGui import QColor

    accent = QColor(16, 136, 204)
    monkeypatch.setattr("plugins.qt_frontend.widgets.tab_panel._ACCENT_TINT", accent)
    item = _add_tab(panel)
    item.set_tree_row(True)
    item.set_selected(True)
    item.resize(240, 44)
    img = item.grab().toImage()
    scale = img.devicePixelRatio()
    center = img.pixelColor(round(120 * scale), round(22 * scale))
    marker = img.pixelColor(round(3 * scale), round(22 * scale))
    assert marker == accent
    # 半透明色预乘往返有量化误差。
    assert abs(center.alphaF() - 0.12) < 0.005
    assert all(abs(a - b) <= 9 for a, b in zip(center.getRgb()[:3], accent.getRgb()[:3]))


def test_tree_row_close_button_hover_only(panel):
    """树行关闭钮：hover 显 → 移出隐（选中不保持）"""
    item = _add_tab(panel)
    item.set_tree_row(True)
    item.set_selected(True)
    assert item._close_btn.isHidden() is True

    item.enterEvent(QEvent(QEvent.Enter))
    assert item._close_btn.isHidden() is False

    item.leaveEvent(QEvent(QEvent.Leave))
    assert item._close_btn.isHidden() is True, "树行移出即隐（选中不保持）"


def test_tree_row_pin_button_hover_and_pinned(panel):
    """树行图钉：hover 显 / 移出隐 / 置顶后常显"""
    item = _add_tab(panel)
    item.set_tree_row(True)
    assert item._pin_btn.isHidden() is True

    item.enterEvent(QEvent(QEvent.Enter))
    assert item._pin_btn.isHidden() is False

    item.leaveEvent(QEvent(QEvent.Leave))
    assert item._pin_btn.isHidden() is True

    # 置顶态常显（移出后仍在）
    item.set_pinned(True)
    assert item._pin_btn.isHidden() is False
    item.set_pinned(False)
    assert item._pin_btn.isHidden() is True


def test_list_mode_hides_pin_button(panel):
    """列表模式：图钉不参与显示（即使置顶态为真）"""
    item = _add_tab(panel)
    item.set_pinned(True)
    assert item._tree_row is False
    assert item._pin_btn.isHidden() is True


def test_set_tree_row_idempotent(panel):
    """set_tree_row 幂等：重复调用无副作用"""
    item = _add_tab(panel)
    height = item.minimumHeight()
    item.set_tree_row(True)
    item.set_tree_row(True)
    assert item.minimumHeight() == 44
    item.set_tree_row(False)
    item.set_tree_row(False)
    assert item.minimumHeight() == height
