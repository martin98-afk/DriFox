# -*- coding: utf-8 -*-
"""消息列表搜索条与高亮所需的轻量文本工具。"""

from __future__ import annotations

from typing import Any, cast

from PyQt5.QtCore import QEvent, pyqtSignal, Qt
from PyQt5.QtGui import QKeyEvent
from PyQt5.QtWidgets import QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSizePolicy

from app.utils.design_tokens import Colors, font_size_css


def searchable_message_text(message: dict[str, Any]) -> str:
    """提取消息中可搜索的文本，图片和其他非文本块不参与匹配。"""
    content = message.get("content", "") if isinstance(message, dict) else ""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = []
    for block in content:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict) and isinstance(block.get("text"), str):
            parts.append(block["text"])
    return "\n".join(parts)


def count_query_matches(text: str, query: str) -> int:
    """统计不重叠的大小写不敏感命中数。"""
    needle = str(query or "").casefold()
    haystack = str(text or "").casefold()
    if not needle:
        return 0
    count = 0
    start = 0
    while True:
        index = haystack.find(needle, start)
        if index < 0:
            return count
        count += 1
        start = index + len(needle)


class MessageSearchBar(QFrame):
    """聊天消息列表上方的浮动搜索条。"""

    queryChanged = pyqtSignal(str)
    nextRequested = pyqtSignal()
    previousRequested = pyqtSignal()
    closed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("messageSearchBar")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFixedHeight(42)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(5)

        self.input = QLineEdit(self)
        self.input.setPlaceholderText("搜索当前会话消息")
        self.input.setClearButtonEnabled(True)
        self.input.setObjectName("messageSearchInput")
        self.input.textChanged.connect(self.queryChanged)
        self.input.returnPressed.connect(self.nextRequested)
        self.input.installEventFilter(self)
        layout.addWidget(self.input, 1)

        self.result_label = QLabel("", self)
        self.result_label.setMinimumWidth(60)
        self.result_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.result_label)

        self.previous_button = QPushButton("↑", self)
        self.previous_button.setToolTip("上一个匹配（Shift+Enter）")
        self.previous_button.setFixedSize(28, 28)
        self.previous_button.clicked.connect(self.previousRequested)
        layout.addWidget(self.previous_button)

        self.next_button = QPushButton("↓", self)
        self.next_button.setToolTip("下一个匹配（Enter）")
        self.next_button.setFixedSize(28, 28)
        self.next_button.clicked.connect(self.nextRequested)
        layout.addWidget(self.next_button)

        self.close_button = QPushButton("×", self)
        self.close_button.setToolTip("关闭搜索（Esc）")
        self.close_button.setFixedSize(28, 28)
        self.close_button.clicked.connect(self.closed)
        layout.addWidget(self.close_button)

        self.refresh_theme()
        self.hide()

    def eventFilter(self, a0, a1):
        if a0 is self.input and a1 is not None and a1.type() == QEvent.Type.KeyPress:
            event = cast(QKeyEvent, a1)
            if event.key() == Qt.Key.Key_Escape:
                self.closed.emit()
                return True
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and bool(
                event.modifiers() & Qt.KeyboardModifier.ShiftModifier
            ):
                self.previousRequested.emit()
                return True
        return super().eventFilter(a0, a1)

    def show_search(self, query: str = "") -> None:
        self.show()
        self.input.setText(query)
        self.input.setFocus()
        self.input.selectAll()

    def set_result_count(self, count: int, current: int | None = None) -> None:
        if not count:
            self.result_label.setText("未找到")
        elif current is not None:
            self.result_label.setText(f"{current}/{count}")
        else:
            self.result_label.setText(f"{count} 处命中")

    def refresh_theme(self) -> None:
        self.setStyleSheet(
            f"QFrame#messageSearchBar {{ background: {Colors.CARD_BG.format(alpha=245)}; "
            f"border: 1px solid {Colors.BORDER}; border-radius: 9px; }}"
            f"QLineEdit#messageSearchInput {{ color: {Colors.TEXT_PRIMARY}; "
            f"background: {Colors.CARD_BG_DIM}; border: 1px solid {Colors.BORDER}; "
            f"border-radius: 6px; padding: 4px 8px; {font_size_css(13)} }}"
            f"QLabel {{ color: {Colors.TEXT_SECONDARY}; {font_size_css(12)} }}"
            "QPushButton { border: none; border-radius: 5px; padding: 0; }"
            f"QPushButton:hover {{ background: {Colors.HOVER_BG}; }}"
        )
