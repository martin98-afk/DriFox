"""会话引用只读预览。编辑态按 ID 后台取摘录；已发消息绝不回落到最新会话。"""

import threading

from PyQt5.QtCore import QSize, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QFont, QSyntaxHighlighter, QTextCharFormat
from PyQt5.QtWidgets import QDialog, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout

from ..utils.app_icon import AppIcon
from ..utils.design_tokens import Colors, font_size_css, qcolor_from_token


def _snapshot(card, sid):
    # 历史卡自带快照。实时卡比预发送线程先创建，需要用所属会话和轮次精确定位。
    saved = getattr(card, "_session_snapshots", None)
    if isinstance(saved, dict):
        return saved.get(sid, "")
    turn = getattr(card, "_turn_id", None)
    manager = getattr(card._parent, "session_manager", None)
    session = manager.get_current_session() if manager else None
    if not turn or not session or session.session_id != getattr(card, "_reference_owner_id", None):
        return ""
    for msg in reversed(session.messages):
        if msg.get("role") == "user" and msg.get("_turn_id") == turn:
            if msg.get("_interject_pending"):
                return None
            return (msg.get("_session_snapshots") or {}).get(sid, "")
    return None


class _SpeakerColors(QSyntaxHighlighter):
    def highlightBlock(self, text):
        if text.startswith(("用户: ", "助手: ")):
            fmt = QTextCharFormat()
            fmt.setFontWeight(QFont.DemiBold)
            fmt.setForeground(qcolor_from_token(Colors.TEXT_ACCENT))
            self.setFormat(0, 3, fmt)


class SessionPreview(QDialog):
    loaded = pyqtSignal(str)

    def __init__(self, edit, link, host, card=None):
        super().__init__(edit.window())
        from .bottom_input_area import _SESSION_MENTION_TYPE, _mention_ink

        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle("会话引用")
        self.setObjectName("sessionReferencePreview")
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self.resize(580, 420)
        self._link = link
        self._card = card
        self._host = host
        Colors.refresh()
        ink = _mention_ink(_SESSION_MENTION_TYPE)
        bg = qcolor_from_token(Colors.INPUT_BG_START).name()
        panel = qcolor_from_token(Colors.CARD_BG_SOLID).name()
        self.setStyleSheet(f"""
            QDialog#sessionReferencePreview {{ background: {panel}; }}
            QLabel {{ background: transparent; color: {Colors.TEXT_PRIMARY}; {font_size_css(13)}; }}
            QLabel#heading {{ {font_size_css(17)}; font-weight: 600; }}
            QLabel#status {{ color: {Colors.TEXT_SECONDARY}; {font_size_css(12)}; }}
            QPlainTextEdit {{ background: {bg}; color: {Colors.INPUT_TEXT}; padding: 12px;
                {font_size_css(14)}; border-radius: 10px; border: 1px solid {Colors.BORDER}; }}
            QPushButton {{ padding: 7px 15px; border: 1px solid {Colors.BORDER}; border-radius: 7px;
                color: {Colors.TEXT_PRIMARY}; background: transparent; {font_size_css(13)}; }}
            QPushButton#source {{ color: {ink.name()}; }}
            QPushButton:hover, QPushButton:focus {{ background: {Colors.HOVER_BG}; border-color: {ink.name()}; }}
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(14)
        header = QHBoxLayout()
        header.setSpacing(10)
        icon = QLabel(self)
        icon.setPixmap(AppIcon.CHAT.icon(color=ink).pixmap(QSize(21, 21)))
        header.addWidget(icon)
        self.heading = QLabel(self)
        self.heading.setObjectName("heading")
        self.heading.setTextFormat(Qt.PlainText)
        self.heading.setMinimumWidth(0)
        header.addWidget(self.heading, 1)
        layout.addLayout(header)
        self.body = QPlainTextEdit(self)
        self.body.setReadOnly(True)
        self.body.setUndoRedoEnabled(False)
        self.body.setAccessibleName("会话引用内容")
        self._highlighter = _SpeakerColors(self.body.document())
        layout.addWidget(self.body, 1)
        footer = QHBoxLayout()
        self.status = QLabel("发送时快照" if card is not None else "当前摘录 · 发送时重新读取", self)
        self.status.setObjectName("status")
        footer.addWidget(self.status, 1)
        self.source = QPushButton("打开原会话", self)
        self.source.setObjectName("source")
        self.source.setEnabled(host is not None)
        self.source.clicked.connect(self._open_source)
        self.source.setAutoDefault(False)
        footer.addWidget(self.source)
        close = QPushButton("关闭", self)
        close.clicked.connect(self.close)
        close.setAutoDefault(False)
        footer.addWidget(close)
        layout.addLayout(footer)
        self.loaded.connect(self._show_body, Qt.QueuedConnection)
        self.body.setPlaceholderText("正在读取引用内容…")
        if card is not None:
            self._attempts = 0
            self._retry = QTimer(self)
            self._retry.setSingleShot(True)
            self._retry.timeout.connect(self._read_snapshot)
            self._read_snapshot()
        else:
            threading.Thread(target=self._read_current, daemon=True, name="session-preview").start()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.heading.setText(self.heading.fontMetrics().elidedText(self._link.title, Qt.ElideMiddle, self.width() - 84))

    def _read_current(self):
        sid = self._link.session_id
        try:
            from drifox_zero.sdk import build_referenced_context

            result = build_referenced_context([sid])
            text = getattr(result, "snapshots", {}).get(sid, "")
        except Exception:
            text = ""
        try:
            self.loaded.emit(text)
        except RuntimeError:
            pass  # 用户已关闭预览

    def _read_snapshot(self):
        try:
            text = _snapshot(self._card, self._link.session_id)
        except (RuntimeError, AttributeError):
            text = ""
        if text is None and self._attempts < 30:
            self.body.setPlaceholderText("等待本轮引用写入…")
            self._attempts += 1
            self._retry.start(200)
            return
        self._show_body(text)

    def _show_body(self, text):
        if not isinstance(text, str) or not text:
            if self._card is None:
                self.body.setPlaceholderText("未找到可引用的内容。原会话可能已移除或没有可用正文。")
            else:
                self.body.setPlaceholderText("本次没有可用的引用快照。可尝试打开原会话。")
            return
        self.body.setPlainText(text)

    def _open_source(self):
        self.close()
        self._host.handle_recommended_question(self._link.session_id, "session")


def show_reference(edit, link):
    owner = edit.parentWidget()
    host = card = None
    while owner is not None:
        if getattr(owner, "role", None) == "user" and hasattr(owner, "_session_refs"):
            card = owner
            host = owner._parent
            break
        if callable(getattr(owner, "handle_recommended_question", None)):
            host = owner
            break
        owner = owner.parentWidget()
    if not callable(getattr(host, "handle_recommended_question", None)):
        host = None
    dialog = SessionPreview(edit, link, host, card)
    dialog.show()
    return dialog
