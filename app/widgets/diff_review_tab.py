"""聊天会话的临时差异审阅页。"""

import hashlib
import weakref
from pathlib import Path

from PyQt5 import sip
from PyQt5.QtCore import QObject, Qt, pyqtSlot
from PyQt5.QtGui import QTextCharFormat, QTextCursor
from PyQt5.QtWebChannel import QWebChannel
from PyQt5.QtWebEngineWidgets import QWebEngineView
from PyQt5.QtWidgets import QApplication

from app.core.infra.webengine_profile import init_shared_web_profile
from app.utils.diff_review_html import REVIEW_CONTROLS
from app.utils.diff_viewer import _DiffWebPage, _cleanup_temp_files, _load_html_to_webview


class _ReviewBridge(QObject):
    def __init__(self, host, owner, session_id, page):
        super().__init__(page)
        self.host = weakref.ref(host)
        self.owner = weakref.ref(owner)
        self.session_id = session_id

    @pyqtSlot(str)
    def copyPath(self, path: str) -> None:
        QApplication.clipboard().setText(path)

    @pyqtSlot(str, result=str)
    def appendDraft(self, text):
        host, owner = self.host(), self.owner()
        if owner is None or sip.isdeleted(owner) or host is None or sip.isdeleted(host):
            return "原会话已关闭"
        if host.get_current_window() is not owner or owner._current_session_id != self.session_id:
            return "请切回打开此差异的会话，再加入评论"
        editor = owner.input_area
        cursor = editor.textCursor()
        cursor.movePosition(QTextCursor.End)
        cursor.insertText(("\n\n" if not editor.document().isEmpty() else "") + text, QTextCharFormat())
        editor.setTextCursor(cursor)
        editor.setFocus()
        return ""


class _ReviewPage(_DiffWebPage):
    def __init__(self, root, parent):
        super().__init__(init_shared_web_profile(QApplication.instance()), parent)
        self.root = root

    def _open_file(self, path):
        target = Path(path)
        if not target.is_absolute() and not self.root:
            return
        super()._open_file(str(self.root / target if self.root else target))


class DiffReviewTab(QWebEngineView):
    @classmethod
    def open_report(cls, host, owner, html, title, project_root=None):
        session_id = owner._current_session_id
        key = (session_id, str(project_root or ""), hashlib.sha256(html.encode()).digest())
        reports = getattr(owner, "_diff_review_tabs", None)
        if reports is None:
            reports = owner._diff_review_tabs = {}
        tab = reports.get(key)
        if tab is None or tab.closed:
            labels = {view.title for view in reports.values() if not view.closed}
            label = title
            suffix = 1
            while label in labels:
                suffix += 1
                label = f"{title} · {suffix}"
            tab = cls(host, owner, session_id, html, label, project_root)
            reports[key] = tab
            tab.destroyed.connect(lambda: reports.pop(key, None) if reports.get(key) is tab else None)
        if not host.is_workbench_visible():
            host.set_workbench_visible(True)
        tab.mount(activate=True)
        return tab

    def __init__(self, host, owner, session_id, html, title, project_root):
        super().__init__(owner)
        self.host = weakref.ref(host)
        self.owner = weakref.ref(owner)
        self.session_id = session_id
        self.title = title
        self.tab_id = f"diff-review-{id(self)}"
        self.closed = False
        self.panel = host.workbench_panel
        self.page_view = _ReviewPage(Path(project_root) if project_root else None, self)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setStyleSheet("background:transparent;")
        self.page_view.setBackgroundColor(Qt.transparent)
        self.setPage(self.page_view)
        self.channel = QWebChannel(self.page_view)
        self.bridge = _ReviewBridge(host, owner, session_id, self.page_view)
        self.channel.registerObject("review", self.bridge)
        self.page_view.setWebChannel(self.channel)
        files = []
        self.destroyed.connect(lambda: _cleanup_temp_files(files))
        html = html.removesuffix("</body></html>") + REVIEW_CONTROLS + "</body></html>"
        _load_html_to_webview(self, html, files)
        owner.destroyed.connect(self.close_review)
        host.activeTabChanged.connect(self.sync_owner)

    def mount(self, *, activate):
        self.panel.open_card_tab(self.tab_id, self.title, self, activate=activate, on_close=self.close_review)

    def sync_owner(self):
        if self.closed:
            return
        owner, host = self.owner(), self.host()
        active = (
            host is not None
            and owner is not None
            and host.get_current_window() is owner
            and owner._current_session_id == self.session_id
        )
        if active and not self.panel.has_card_tab(self.tab_id):
            self.mount(activate=False)
        elif not active and self.panel.close_card_tab(self.tab_id):
            self.setParent(owner)

    def close_review(self):
        if self.closed:
            return
        self.closed = True
        if not sip.isdeleted(self.panel):
            self.panel.close_card_tab(self.tab_id)
        self.deleteLater()
