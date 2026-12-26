"""文档挂起后可从当前实例恢复草稿。"""

from PyQt5.QtCore import pyqtSignal

from .webui import WebUIPage


class PluginPage(WebUIPage):
    title = "便签"
    closed = pyqtSignal()

    def __init__(self, parent=None):
        self._draft = ""
        super().__init__(parent)

    def build(self):
        self.emit("state", {"title": self.title, "draft": self._draft})

    def rpc_change(self, text: str):
        self._draft = text

    def show_card(self):
        self.show()

    refresh_theme = WebUIPage.refresh_style
