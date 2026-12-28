# -*- coding: utf-8 -*-
"""独立报错卡片：错误类型 + 摘要 + 可折叠详情 + 重试/复制。

参考 codefox 的 AssistantErrorMessage：报错不再作为正文文本追加，
而是独立成卡，带「重试」一键发送继续任务。
"""

import re
from typing import NamedTuple

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from ..utils.appearance import get_font_family_css
from ..utils.design_tokens import scale_font_size

_ERROR_TAG_RE = re.compile(r"^\s*\[([^\]\n]{1,24})\]\s*(.*)$", re.S)
_DETAIL_SEPS = (
    "\n\n详情:",
    "\n详情:",
    "详情:",
    "详情：",
    "\n\n原始错误：",
    "\n原始错误：",
    "原始错误：",
)


def parse_error_message(error_message: str) -> tuple[str, str, str]:
    """把 worker 错误文本拆成 (标题, 摘要, 详情)。

    错误文本约定 ``[类型] 摘要。详情: 原始错误``；无 ``[类型]`` 前缀时
    标题回退「请求失败」，整段作为摘要。
    """
    text = (error_message or "").strip()
    if not text:
        return "请求失败", "", ""
    m = _ERROR_TAG_RE.match(text)
    if m:
        title, rest = m.group(1).strip(), m.group(2).strip()
    else:
        title, rest = "请求失败", text
    detail = ""
    for sep in _DETAIL_SEPS:
        idx = rest.find(sep)
        if idx != -1:
            detail = rest[idx + len(sep) :].strip()
            rest = rest[:idx].strip()
            break
    return title, rest, detail


class ErrorNoticeColors(NamedTuple):
    bg: str
    border: str
    accent: str
    title: str
    summary: str
    detail_bg: str
    button: str
    button_hover: str
    retry_bg: str
    retry_hover: str


def error_notice_colors() -> ErrorNoticeColors:
    try:
        from ..utils.theme_manager import theme_manager

        is_light = theme_manager.is_light_theme()
    except Exception:
        is_light = False
    if is_light:
        bg = "#FAF8F8"
        border = "#E8DBDB"
        accent = "#AD3A3A"
        title_color = "#302B2B"
        summary_color = "#554B4B"
        detail_bg = "#F1ECEC"
        btn_color = "#645858"
        btn_hover = "#EDE6E6"
        retry_bg = "#F3E4E4"
        retry_hover = "#EED9D9"
    else:
        bg = "rgba(239, 68, 68, 0.04)"
        border = "rgba(223, 148, 148, 0.22)"
        accent = "#F2A5A5"
        title_color = "#F1EAEA"
        summary_color = "#CEC4C4"
        detail_bg = "rgba(0, 0, 0, 0.20)"
        btn_color = "#C2B5B5"
        btn_hover = "rgba(255, 255, 255, 0.08)"
        retry_bg = "rgba(242, 165, 165, 0.13)"
        retry_hover = "rgba(242, 165, 165, 0.22)"
    return ErrorNoticeColors(
        bg, border, accent, title_color, summary_color, detail_bg, btn_color, btn_hover, retry_bg, retry_hover
    )


class ErrorCard(QFrame):
    """独立报错卡片：标题行（图标 + 类型 + 按钮）+ 摘要 + 可折叠详情。"""

    retryRequested = pyqtSignal()
    copyRequested = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("errorCard")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self._details_open = False
        self._detail_text = ""
        self._raw_text = ""
        self._build_ui()
        self.refresh_theme()

    def _build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 10, 12, 10)
        outer.setSpacing(8)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(8)

        self._icon = QLabel("⚠", self)
        self._icon.setObjectName("errorCardIcon")
        head.addWidget(self._icon)

        self._title = QLabel("", self)
        self._title.setObjectName("errorCardTitle")
        head.addWidget(self._title)

        head.addStretch(1)

        self._toggle_btn = QPushButton("查看详情", self)
        self._toggle_btn.setObjectName("errorCardToggle")
        self._toggle_btn.setCursor(Qt.PointingHandCursor)
        self._toggle_btn.clicked.connect(self._toggle_details)
        head.addWidget(self._toggle_btn)

        self._retry_btn = QPushButton("重试", self)
        self._retry_btn.setObjectName("errorCardRetry")
        self._retry_btn.setCursor(Qt.PointingHandCursor)
        self._retry_btn.clicked.connect(self.retryRequested.emit)
        head.addWidget(self._retry_btn)

        self._copy_btn = QPushButton("复制", self)
        self._copy_btn.setObjectName("errorCardCopy")
        self._copy_btn.setCursor(Qt.PointingHandCursor)
        self._copy_btn.clicked.connect(self._copy_details)
        head.addWidget(self._copy_btn)

        outer.addLayout(head)

        self._summary = QLabel("", self)
        self._summary.setObjectName("errorCardSummary")
        self._summary.setWordWrap(True)
        self._summary.setTextInteractionFlags(Qt.TextSelectableByMouse)
        outer.addWidget(self._summary)

        self._detail = QLabel("", self)
        self._detail.setObjectName("errorCardDetail")
        self._detail.setWordWrap(True)
        self._detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
        outer.addWidget(self._detail)

    def set_error(self, error_message: str):
        title, summary, detail = parse_error_message(error_message)
        self._raw_text = (error_message or "").strip()
        self._title.setText(title)
        self._summary.setText(summary)
        self._summary.setVisible(bool(summary))
        self._detail_text = detail
        self._detail.setText(detail)
        self._detail.setVisible(bool(detail) and self._details_open)
        self._toggle_btn.setVisible(bool(detail))
        self._toggle_btn.setText("隐藏详情" if self._details_open else "查看详情")

    def _toggle_details(self):
        self._details_open = not self._details_open
        self._detail.setVisible(self._details_open and bool(self._detail_text))
        self._toggle_btn.setText("隐藏详情" if self._details_open else "查看详情")

    def _copy_details(self):
        self.copyRequested.emit(self._raw_text)

    def refresh_theme(self):
        bg, border, accent, title_color, summary_color, detail_bg, btn_color, btn_hover, retry_bg, retry_hover = (
            error_notice_colors()
        )
        font_css = get_font_family_css()
        self.setStyleSheet(
            f"""
            QFrame#errorCard {{
                background-color: {bg};
                border: 1px solid {border};
                border-radius: 8px;
            }}
            QLabel#errorCardIcon {{
                color: {accent};
                font-size: {scale_font_size(14)}px;
                background: transparent;
                border: none;
            }}
            QLabel#errorCardTitle {{
                color: {title_color};
                font-size: {scale_font_size(13)}px;
                font-weight: 700;
                background: transparent;
                border: none;
                {font_css}
            }}
            QLabel#errorCardSummary {{
                color: {summary_color};
                font-size: {scale_font_size(12)}px;
                background: transparent;
                border: none;
                {font_css}
            }}
            QLabel#errorCardDetail {{
                color: {summary_color};
                background-color: {detail_bg};
                border: none;
                border-radius: 6px;
                padding: 8px 10px;
                font-family: Consolas, Menlo, monospace;
                font-size: {scale_font_size(12)}px;
            }}
            QPushButton#errorCardToggle, QPushButton#errorCardCopy {{
                color: {btn_color};
                background: transparent;
                border: none;
                border-radius: 6px;
                padding: 4px 8px;
                font-size: {scale_font_size(12)}px;
                {font_css}
            }}
            QPushButton#errorCardToggle:hover, QPushButton#errorCardCopy:hover {{
                background-color: {btn_hover};
            }}
            QPushButton#errorCardRetry {{
                color: {accent};
                background-color: {retry_bg};
                border: none;
                border-radius: 6px;
                padding: 4px 14px;
                font-size: {scale_font_size(12)}px;
                font-weight: 600;
                {font_css}
            }}
            QPushButton#errorCardRetry:hover {{
                background-color: {retry_hover};
            }}
        """
        )
