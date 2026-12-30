"""工作台差异页的宿主动作，按原会话校验评论写入目标。"""

from pathlib import Path
import weakref

from PyQt5 import sip
from PyQt5.QtCore import QObject, Qt, QUrl, pyqtSlot
from PyQt5.QtCore import pyqtProperty  # pyright: ignore[reportAttributeAccessIssue]  # PyQt5 自带存根缺少此装饰器
from PyQt5.QtGui import QDesktopServices, QTextCursor
from PyQt5.QtWidgets import QApplication, QMessageBox

from ..utils.input_context import create_context
from .diff_snapshot import SnapshotReport, toggle_snapshot_change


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
        if clipboard := QApplication.clipboard():
            clipboard.setText(text)


class ReviewBridge(ClipboardBridge):
    def __init__(self, host, owner, session_id, page):
        super().__init__(page)
        self.host = weakref.ref(host)
        self.owner = weakref.ref(owner)
        self.session_id = session_id
        self.snapshots = {}
        self.reverted = {}
        self._confirming = False

    def bind_report(self, html):
        self.snapshots = html.snapshots.copy() if isinstance(html, SnapshotReport) else {}
        self.reverted.clear()

    @pyqtProperty("QStringList", constant=True)
    def reversibleFiles(self):
        return list(self.snapshots)

    def _active(self):
        host, owner = self.host(), self.owner()
        return (
            owner is not None
            and not sip.isdeleted(owner)
            and host is not None
            and not sip.isdeleted(host)
            and host.get_current_window() is owner
            and owner._current_session_id == self.session_id
        )

    def _confirm(self, target, a, b, c, d, undo):
        title = "撤销此改动块" if undo else "重新应用此改动块"
        box = QMessageBox(self.owner())
        box.setWindowTitle(title)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(
            f"{title}？\n{target}\n旧版从第 {a + 1} 行起 {b - a} 行，新版从第 {c + 1} 行起 {d - c} 行。"
            "\n将更新磁盘文件，审阅页仍显示原回合快照。"
        )
        box.setStandardButtons(QMessageBox.Ok | QMessageBox.Cancel)
        box.setDefaultButton(QMessageBox.Cancel)
        return box.exec() == QMessageBox.Ok

    @pyqtSlot(str, int, bool, result="QString")
    def toggleChange(self, path, index, undo):
        pair = self.snapshots.get(path)
        if not pair or not self.project_root or not self._active() or self._confirming:
            return "该文件或会话当前不可还原"

        def confirm(*args):
            return self._confirm(*args) and self._active() and self.snapshots.get(path) is pair

        self._confirming = True
        try:
            return toggle_snapshot_change(
                Path(path), self.project_root, pair, self.reverted.setdefault(path, set()), index, undo, confirm
            )
        except (OSError, ValueError) as exc:
            return str(exc)
        finally:
            self._confirming = False

    @pyqtSlot(str, str, result="QString")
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
        except OSError, ValueError:
            return "保存审阅引用失败"
        # 先移到末尾，避免内联引用替换用户在草稿里选中的正文。
        cursor = editor.textCursor()
        cursor.movePosition(QTextCursor.End)
        editor.setTextCursor(cursor)
        editor.files_dropped.emit([path])
        editor.setFocus()
        return ""
