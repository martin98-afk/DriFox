# -*- coding: utf-8 -*-
"""设置表单通用控件：无滚轮下拉框 + 标签-控件行布局。"""

from typing import Tuple

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QHBoxLayout, QWidget
from ....qt.controls import BodyLabel, ComboBox


class NoWheelComboBox(ComboBox):
    """禁用滚轮切换的普通下拉框（防止误触）"""

    def wheelEvent(self, event):
        event.ignore()


def _make_row(label_text: str, widget: QWidget, label_width: int = 70) -> Tuple[QHBoxLayout, "BodyLabel"]:
    """构造一行：右对齐标签 + 输入控件"""
    row = QHBoxLayout()
    row.setSpacing(8)
    label = BodyLabel(label_text)
    label.setFixedWidth(label_width)
    label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
    row.addWidget(label)
    row.addWidget(widget, 1)
    return row, label
