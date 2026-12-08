"""独立窗口中的 Servo 差异报告和工具参数预览。"""

from pathlib import Path

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QDialog, QHBoxLayout

from app.utils.diff_html import DiffHtmlGenerator, ToolPayloadHtmlGenerator
from app.widgets.diff_review_tab import DiffReviewView

__all__ = ["DiffHtmlGenerator", "DiffViewerWindow", "ToolPayloadHtmlGenerator"]


class DiffViewerWindow:
    _instances = []

    def __init__(self, parent=None, title: str = "文件差异对比"):
        self._window = QDialog(parent)
        self._window.setWindowTitle(title)
        self._window.resize(1300, 850)
        self._window.setAttribute(Qt.WA_DeleteOnClose, True)
        if parent:
            self._window.setWindowFlags(self._window.windowFlags() | Qt.WindowModal)
        layout = QHBoxLayout(self._window)
        layout.setContentsMargins(0, 0, 0, 0)
        self._webview = DiffReviewView(self._window, Path.cwd(), review=False)
        layout.addWidget(self._webview)
        self._window.destroyed.connect(self._on_closed)
        self._instances.append(self)

    def _on_closed(self):
        self._instances.remove(self)
        self._webview = None
        self._window = None

    def load_html(self, html_content: str):
        self._webview.load_report(html_content)

    def show(self):
        self._window.show()
        self._window.raise_()
        self._window.activateWindow()

    def close(self):
        if self._window is not None:
            self._window.close()

    @property
    def widget(self):
        return self._window
