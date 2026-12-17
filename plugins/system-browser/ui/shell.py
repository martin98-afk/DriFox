"""只允许本地界面向浏览器控制器发送明确的动作。"""

import json
from pathlib import Path

from loguru import logger
from PyQt5.QtCore import QObject, pyqtSlot
from PyQt5.QtWebChannel import QWebChannel

from app.plugins.sdk import WebView


class ShellBridge(QObject):
    @pyqtSlot(str, str)
    def dispatch(self, action, payload):
        card = self.parent()
        try:
            card.handle_action(action, json.loads(payload))
        except Exception:
            logger.exception("浏览器动作执行失败 {}", action)
            card._set_status("操作失败，请重试")


class BrowserShell(WebView):
    def __init__(self, card):
        super().__init__(card)
        self.ready = False
        self.channel = QWebChannel(self)
        self.bridge = ShellBridge(card)
        self.channel.registerObject("browser", self.bridge)
        self.page().setWebChannel(self.channel)
        # 浏览器外框与网页缩放相互独立。
        self.controlWheel.connect(lambda *_: None)
        root = Path(__file__).parent
        html = (root / "shell.html").read_text(encoding="utf-8")
        for name in ("shell.css", "shell.js"):
            html = html.replace("/*" + name + "*/", (root / name).read_text(encoding="utf-8"))
        self.setHtml(html)

    def send(self, event, value=None):
        if self.ready:
            payload = json.dumps([event, value], separators=(",", ":"))
            self.page().runJavaScript(f"window.receive(...{payload})")
