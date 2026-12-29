# -*- coding: utf-8 -*-
"""FlowLayout sizeHint 回归：高度必须与上报宽度自洽

背景
----
附件栏用 FlowLayout 承载 AttachmentChip。容器 QWidget 的 sizeHint 高度是
「用 sizeHint 上报的宽度再算一次 heightForWidth」的结果，若 width 上报
「最宽单个子项」，每加一个附件就算成多一行 —— 表现是输入框附件与正文之间
莫名多出一截空白（附件只有一行时也一样）。
"""

import sys
from pathlib import Path

import pytest
from PyQt5.QtCore import QSize
from PyQt5.QtWidgets import (
    QApplication,
    QFrame,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from plugins.qt_frontend.widgets.flow_layout import FlowLayout  # noqa: E402


@pytest.fixture(scope="module")
def _qapp():
    return QApplication.instance() or QApplication(sys.argv)


class _Chip(QFrame):
    """固定尺寸占位，等价 AttachmentChip（26 高、宽度上限内）"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(26)
        self.setFixedWidth(190)
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)


def _make_row(width: int = 1400):
    container = QWidget()
    container.resize(width, 120)
    layout = QVBoxLayout(container)
    layout.setContentsMargins(8, 8, 8, 8)
    layout.setSpacing(0)

    host = QWidget(container)
    host.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
    flow = FlowLayout(host, spacing=6, margins=0)
    flow.setContentsMargins(8, 8, 8, 2)
    layout.addWidget(host)
    layout.addStretch(1)

    container.show()
    QApplication.processEvents()
    return container, host, flow


def test_size_hint_height_stays_single_row(_qapp):
    """同一行内追加子项，容器 sizeHint 高度不应累加"""
    container, host, flow = _make_row()
    heights = []
    for _ in range(4):
        flow.addWidget(_Chip(host))
        host.updateGeometry()
        QApplication.processEvents()
        heights.append(host.sizeHint().height())

    single_row = flow.heightForWidth(host.width())
    assert heights == [single_row] * 4, f"行高应恒定，实际 {heights}"
    container.close()


def test_size_hint_width_matches_height_basis(_qapp):
    """sizeHint 的宽高必须自洽：用它的 width 回调 heightForWidth 结果一致"""
    container, host, flow = _make_row()
    for _ in range(3):
        flow.addWidget(_Chip(host))
    host.updateGeometry()
    QApplication.processEvents()

    hint = flow.sizeHint()
    assert hint.height() == flow.heightForWidth(hint.width()), "宽高不自洽 → 外层会按窄宽算出多行高度"
    assert hint.width() == host.width()
    container.close()


def test_wrapping_still_grows_height(_qapp):
    """宽度不足时仍要正确换行增高（修复不能把多行压成一行）"""
    container, host, flow = _make_row(width=460)  # 一行只放得下 2 个 chip
    for _ in range(6):
        flow.addWidget(_Chip(host))
    host.updateGeometry()
    QApplication.processEvents()

    hint = host.sizeHint()
    expected = 8 + 3 * 26 + 2 * 6 + 2  # 3 行 + 2 个行间距 + 上下 margins
    assert hint.height() == expected, f"6 个 chip 在 460 宽下应排 3 行，实际 {hint.height()} != {expected}"
    container.close()


@pytest.mark.parametrize("balance, first_row", [(False, 7), (True, 4)])
def test_wrap_welcome_tabs_without_reordering_or_moving_attachment_chips(qtbot, balance, first_row):
    host = QWidget()
    qtbot.addWidget(host)
    flow = FlowLayout(host, spacing=6, balance_rows=balance)
    tabs = []
    for width in (55, 55, 55, 55, 87, 87, 55, 55):
        tab = QWidget(host)
        tab.setFixedSize(width, 28)
        flow.addWidget(tab)
        tabs.append(tab)
    host.resize(510, 100)
    host.show()
    qtbot.waitUntil(lambda: tabs[-1].y() > tabs[0].y())
    assert [t.y() for t in tabs] == [0] * first_row + [34] * (len(tabs) - first_row)
    assert tabs == sorted(tabs, key=lambda t: (t.y(), t.x()))
    assert all(t.geometry().right() < host.width() for t in tabs)
    assert flow.heightForWidth(host.width()) == 62
    host.resize(720, 100)
    qtbot.waitUntil(lambda: all(t.y() == 0 for t in tabs))
    assert flow.heightForWidth(host.width()) == 28
