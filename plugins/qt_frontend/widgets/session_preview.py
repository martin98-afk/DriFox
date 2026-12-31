"""会话引用只读预览。编辑态按 ID 后台取摘录；已发消息绝不回落到最新会话。"""

import threading
import weakref
from uuid import uuid4

from PyQt5.QtCore import QObject, Qt, QTimer, pyqtSignal, pyqtSlot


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


class _ReferenceRequest(QObject):
    """Qt 仅负责异步调度。预览器通过两条数据消息接收占位文字和正文。"""

    loaded = pyqtSignal(str)

    def __init__(self, edit, link, card, preview):
        super().__init__(edit)
        self._sid = link.session_id
        self._card = weakref.ref(card) if card is not None else None
        self._preview = preview
        self._id = uuid4().hex
        self._attempts = 0
        self.loaded.connect(self._show_body, Qt.QueuedConnection)

    def start(self, title):
        snapshot = self._card is not None
        if not self._preview(
            {
                "op": "open",
                "id": self._id,
                "title": title,
                "content_type": "text/plain",
                "content": "等待本轮引用写入…" if snapshot else "正在读取引用内容…",
                "session_id": self._sid,
                "status": "发送时快照" if snapshot else "当前摘录",
            }
        ):
            self.deleteLater()
            return False
        if snapshot:
            self._read_snapshot()
        else:
            threading.Thread(target=self._read_current, daemon=True, name="session-preview").start()
        return True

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
            pass  # 输入框已销毁，不再投递正文

    def _read_snapshot(self):
        card = self._card()
        try:
            text = _snapshot(card, self._sid) if card is not None else ""
        except RuntimeError, AttributeError:
            text = ""
        if text is None and self._attempts < 30:
            if not self._attempts:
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
            text = (
                "未找到可引用的内容。原会话可能已移除或没有可用正文。"
                if self._card is None
                else "本次没有可用的引用快照。可尝试打开原会话。"
            )
        try:
            self._preview({"op": "update", "id": self._id, "content": text})
        except PermissionError, RuntimeError:
            pass  # 等待期间已撤权或卸载。
        finally:
            self.deleteLater()


def show_reference(edit, link):
    from drifox_zero.sdk import caps_for

    owner = edit.parentWidget()
    card = None
    while owner is not None:
        if getattr(owner, "role", None) == "user" and hasattr(owner, "_session_refs"):
            card = owner
            break
        if callable(getattr(owner, "handle_recommended_question", None)):
            break
        owner = owner.parentWidget()
    preview = caps_for("document.preview", surface="ui")
    if not preview or not _ReferenceRequest(edit, link, card, preview).start(link.title):
        from ..qt.info_bar import InfoBar

        InfoBar.warning("无法预览会话", "没有可用的文档预览插件。", parent=edit.window())
