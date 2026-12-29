"""会话引用只读预览。编辑态按 ID 后台取摘录；已发消息绝不回落到最新会话。"""

import threading
import weakref

from PyQt5 import sip
from PyQt5.QtCore import Qt, QTimer, pyqtSignal, pyqtSlot
from PyQt5.QtGui import QFont, QSyntaxHighlighter, QTextBlockFormat, QTextCharFormat, QTextCursor, QTextDocument

from ..utils.design_tokens import Colors, qcolor_from_token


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
            from .bottom_input_area import _SESSION_MENTION_TYPE, _mention_ink

            fmt = QTextCharFormat()
            fmt.setFontWeight(QFont.DemiBold)
            ink = _mention_ink(_SESSION_MENTION_TYPE) if text.startswith("用户:") else qcolor_from_token(Colors.TEXT_ACCENT)
            fmt.setForeground(ink)
            self.setFormat(0, 3, fmt)


class _ReferenceDocument(QTextDocument):
    """每次点击独立一份文档；切走后即使读取晚到，也不能写入下一份预览。"""

    loaded = pyqtSignal(str)

    def __init__(self, sid, host, card):
        super().__init__()
        self._sid = sid
        self._host = weakref.ref(host) if host is not None else None
        self._card = weakref.ref(card) if card is not None else None
        self._attempts = 0
        self._highlighter = _SpeakerColors(self)
        self.loaded.connect(self._show_body, Qt.QueuedConnection)

    def start(self):
        if self._card is not None:
            self._read_snapshot()
        else:
            self.setPlainText("正在读取引用内容…")
            threading.Thread(target=self._read_current, daemon=True, name="session-preview").start()

    def _read_current(self):
        try:
            from drifox_zero.sdk import build_referenced_context

            result = build_referenced_context([self._sid])
            text = getattr(result, "snapshots", {}).get(self._sid, "")
        except Exception:
            text = ""
        try:
            self.loaded.emit(text)
        except RuntimeError:
            pass  # 已切走，文档由预览页释放

    def _read_snapshot(self):
        card = self._card()
        try:
            text = _snapshot(card, self._sid) if card is not None else ""
        except (RuntimeError, AttributeError):
            text = ""
        if text is None and self._attempts < 30:
            if not self._attempts:
                self.setPlainText("等待本轮引用写入…")
                self._retry = QTimer(self)
                self._retry.setSingleShot(True)
                self._retry.timeout.connect(self._read_snapshot)
            self._attempts += 1
            self._retry.start(200)
            return
        self._show_body(text)

    @pyqtSlot(str)
    def _show_body(self, text):
        if not text:
            text = ("未找到可引用的内容。原会话可能已移除或没有可用正文。" if self._card is None
                    else "本次没有可用的引用快照。可尝试打开原会话。")
        self.setPlainText(text)
        cursor = QTextCursor(self)
        cursor.select(QTextCursor.Document)
        fmt = QTextBlockFormat()
        fmt.setLineHeight(145, QTextBlockFormat.ProportionalHeight)
        cursor.mergeBlockFormat(fmt)

    def open_source(self):
        host = self._host()
        if host is not None and not sip.isdeleted(host):
            host.handle_recommended_question(self._sid, "session")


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
    from ..ui_plugin_registry import UIPluginRegistry

    page = UIPluginRegistry.get_instance().open_workbench_page("file-tree")
    preview = getattr(page, "preview_readonly", None)
    if not callable(preview):
        from ..qt.info_bar import InfoBar

        InfoBar.warning("无法预览会话", "请启用或更新文件树插件。", parent=edit.window())
        return
    Colors.refresh()
    document = _ReferenceDocument(link.session_id, host, card)
    if preview(
        link.title, document, status="发送时快照" if card is not None else "当前摘录",
        action_text="打开原会话", on_action=document.open_source if host is not None else None,
    ):
        document.start()
