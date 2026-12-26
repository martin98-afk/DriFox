"""聊天会话的临时差异审阅页。"""

from collections.abc import Callable
import hashlib
from typing import cast
import weakref
from pathlib import Path

from PyQt5 import sip
from PyQt5.QtCore import QEvent, Qt, pyqtBoundSignal
from PyQt5.QtWebChannel import QWebChannel

from app.utils.diff_review_html import review_document
from app.widgets.diff_review_bridge import ClipboardBridge, ReviewBridge
from app.widgets.servo_channel import LocalDocumentTransport
from app.widgets.servo_view import ServoView, chat_servo_owner


class DiffReviewView(ServoView):
    """工作台共用的差异渲染器。只有对话审阅页提供行评论桥接。"""

    def __init__(
        self, parent, project_root, bridge_factory: Callable[[QWebChannel], ClipboardBridge] = ClipboardBridge
    ):
        # 本地文档统一并入全局聊天共享宿主，避免每个差异页各起独立 Servo 进程。
        super().__init__(parent, transparent=True, chat_owner=chat_servo_owner(parent))
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.channel = QWebChannel(self)
        self.bridge = bridge_factory(self.channel)
        self.bridge.project_root = Path(project_root) if project_root else None
        self.channel.registerObject("review", self.bridge)
        self.transport = LocalDocumentTransport(self, self.channel, "connectDiffReview")

    def event(self, event):
        if event.type() == QEvent.Type.ShortcutOverride and getattr(self, "_has_diff", False):
            if (
                event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier)
                and event.key()
                in (Qt.Key.Key_F, Qt.Key.Key_G, Qt.Key.Key_Plus, Qt.Key.Key_Equal, Qt.Key.Key_Minus, Qt.Key.Key_0)
            ) or (
                event.modifiers() == Qt.KeyboardModifier.AltModifier and event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down)
            ):
                event.accept()
                return True
        return super().event(event)

    def load_report(self, html):
        self._has_diff = bool(html and 'id="diff-scroll"' in html)
        if isinstance(self.bridge, ReviewBridge):
            self.bridge.bind_report(html)
        self.setHtml(review_document(html) if html else "")
        self.transport.bind_document(self.url())


class DiffReviewTab(DiffReviewView):
    @classmethod
    def open_report(cls, host, owner, html, title, project_root=None, *, preview_slot=None):
        session_id = owner._current_session_id
        # 消息审阅仍按内容去重；插件连续选文件时复用同一会话、项目下的预览页。
        identity = ("preview", preview_slot) if preview_slot else hashlib.sha256(html.encode()).digest()
        if snapshots := getattr(html, "snapshots", None):
            identity = (identity, tuple(snapshots.items()))
        key = (session_id, str(project_root or ""), identity)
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
            cast(pyqtBoundSignal, tab.destroyed).connect(
                lambda: reports.pop(key, None) if reports.get(key) is tab else None
            )
        elif preview_slot:
            tab.title = title
            tab.load_report(html)
        if not host.is_workbench_visible():
            host.set_workbench_visible(True, auto=True)
        tab.mount(activate=True)
        return tab

    def __init__(self, host, owner, session_id, html, title, project_root):
        super().__init__(owner, project_root, lambda page: ReviewBridge(host, owner, session_id, page))
        self.host = weakref.ref(host)
        self.owner = weakref.ref(owner)
        self.session_id = session_id
        self.title = title
        self.tab_id = f"diff-review-{id(self)}"
        self.closed = False
        self.panel = host.workbench_panel
        self.load_report(html)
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
            self.panel.close_card_tab(self.tab_id, user=True)
        self.deleteLater()
