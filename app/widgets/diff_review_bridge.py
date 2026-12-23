"""工作台差异页的宿主动作，按原会话校验评论写入目标。"""

from pathlib import Path
import weakref

from PyQt5 import sip
from PyQt5.QtCore import QObject, QUrl, pyqtSlot
from PyQt5.QtGui import QDesktopServices, QTextCursor
from PyQt5.QtWidgets import QApplication

from app.utils.input_context import create_context


class ClipboardBridge(QObject):
    project_root: Path | None = None

    @pyqtSlot(str)
    def openFile(self, path: str) -> None:
        target = Path(path)
        if not target.is_absolute():
            if self.project_root is None:
                return
            target = self.project_root / target
        if target.is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    @pyqtSlot(str)
    def copyText(self, text: str) -> None:
        QApplication.clipboard().setText(text)


class ReviewBridge(ClipboardBridge):
    def __init__(self, host, owner, session_id, page):
        super().__init__(page)
        self.host = weakref.ref(host)
        self.owner = weakref.ref(owner)
        self.session_id = session_id

    @pyqtSlot(str, str, result=str)
    def appendDraft(self, title, text):
        host, owner = self.host(), self.owner()
        if owner is None or sip.isdeleted(owner) or host is None or sip.isdeleted(host):
            return "原会话已关闭"
        if host.get_current_window() is not owner or owner._current_session_id != self.session_id:
            return "请切回打开此差异的会话，再加入评论"
        editor = owner.input_area
        if not hasattr(editor, "files_dropped") or not editor.receivers(editor.files_dropped):
            return "输入框不支持引用附件"
        try:
            path = create_context(title, text)
        except (OSError, ValueError):
            return "保存审阅引用失败"
        editor.files_dropped.emit([path])
        cursor = editor.textCursor()
        cursor.movePosition(QTextCursor.End)
        editor.setTextCursor(cursor)
        editor.setFocus()
        return ""
