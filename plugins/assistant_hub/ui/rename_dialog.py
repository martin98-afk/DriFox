# -*- coding: utf-8 -*-
"""rename_dialog.py — 通用命名弹窗（新建助手 / 新建技能）"""

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout
from drifox_zero.sdk import BodyLabel, LineEdit, MaskDialogBase

from drifox_zero.sdk import Colors, font_size_css, readable_text_on
from drifox_zero.sdk import get_font_family_css


class RenameDialog(MaskDialogBase):
    """命名弹窗：确认后发出 confirmed(str)"""

    confirmed = pyqtSignal(str)

    def __init__(self, title: str, hint: str = "", default: str = "", parent=None):
        super().__init__(parent)
        self.setShadowEffect(60, (0, 10), QColor(0, 0, 0, 100))
        self.setClosableOnMaskClicked(True)
        self.setDraggable(True)
        self.setMaskColor(QColor(0, 0, 0, 76))
        self.widget.setObjectName("renameDialog")
        self.widget.setStyleSheet(
            f"""
            #renameDialog {{
                background: {Colors.CONTENT_BG};
                border: 1px solid {Colors.BORDER};
                border-radius: 8px;
            }}
        """
        )
        v = QVBoxLayout(self.widget)
        v.setContentsMargins(20, 18, 20, 18)
        v.setSpacing(10)

        self._title = BodyLabel(title, self.widget)
        self._title.setStyleSheet(
            f"color: {Colors.TEXT_PRIMARY}; {get_font_family_css()} {font_size_css(14)}; font-weight: 600;"
        )
        v.addWidget(self._title)

        if hint:
            h = QLabel(hint, self.widget)
            h.setWordWrap(True)
            h.setStyleSheet(f"color: {Colors.TEXT_MUTED}; {get_font_family_css()} {font_size_css(11)}")
            v.addWidget(h)

        self._input = LineEdit(self.widget)
        self._input.setPlaceholderText("输入名称")
        self._input.setText(default)
        self._input.setFixedHeight(34)
        self._input.setClearButtonEnabled(True)
        self._input.setStyleSheet(
            f"""
            LineEdit {{
                background: {Colors.INPUT_BG_START};
                border: 1px solid {Colors.INPUT_BORDER};
                color: {Colors.INPUT_TEXT};
                padding: 4px 10px;
                border-radius: 6px;
                {get_font_family_css()} {font_size_css(13)}
            }}
            LineEdit:focus {{ border-color: {Colors.INFO}; }}
        """
        )
        v.addWidget(self._input)

        btns = QHBoxLayout()
        btns.addStretch()
        cancel = QPushButton("取消", self.widget)
        cancel.setFixedHeight(32)
        cancel.setCursor(Qt.PointingHandCursor)
        cancel.setStyleSheet(
            f"""
            QPushButton {{
                background: transparent;
                color: {Colors.TEXT_PRIMARY};
                border: 1px solid {Colors.BORDER};
                border-radius: 8px;
                padding: 4px 26px;
                {get_font_family_css()} {font_size_css(12)}
            }}
            QPushButton:hover {{ background: {Colors.HOVER_BG}; border-color: {Colors.TEXT_ACCENT}; }}
        """
        )
        cancel.clicked.connect(self.close)
        confirm = QPushButton("确定", self.widget)
        confirm.setFixedHeight(32)
        confirm.setCursor(Qt.PointingHandCursor)
        confirm.setDefault(True)
        confirm.setEnabled(bool(default.strip()))
        self._input.textChanged.connect(lambda text: confirm.setEnabled(bool(text.strip())))
        confirm.setStyleSheet(
            f"""
            QPushButton {{
                background: {Colors.TEXT_ACCENT};
                color: {readable_text_on(Colors.TEXT_ACCENT, "#ffffff")};
                border: none;
                border-radius: 8px;
                padding: 4px 26px;
                {get_font_family_css()} {font_size_css(12)}
                font-weight: 600;
            }}
            QPushButton:disabled {{ background: {Colors.HOVER_BG}; color: {Colors.TEXT_MUTED}; }}
        """
        )
        confirm.clicked.connect(self._accept)
        btns.addWidget(cancel)
        btns.addWidget(confirm)
        v.addLayout(btns)

        self.widget.setFixedSize(380, self.widget.sizeHint().height() + 40)
        # 对齐 plugin-marketplace 模式：widget 留在 MaskDialogBase 的 _hBox
        # 布局里自动居中，不手动 move/resizeEvent 干预（会与布局互相覆盖）。

    def _accept(self) -> None:
        txt = self._input.text().strip()
        if not txt:
            return
        self.confirmed.emit(txt)
        self.accept()

    def showEvent(self, e):
        super().showEvent(e)
        self._input.setFocus()
        self._input.selectAll()
