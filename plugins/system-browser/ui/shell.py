"""只允许本地界面向浏览器控制器发送明确的动作。"""

import json
from pathlib import Path

from loguru import logger
from PyQt5.QtCore import QEvent, QObject, Qt, QTimer, pyqtSlot
from PyQt5.QtWebChannel import QWebChannel
from PyQt5.QtWidgets import QLabel

from drifox_zero.sdk import WebView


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


class BrowserNotice(QLabel):
    """浮在浏览器视口内。鼠标移到提示上时让开，原来的点击仍发给网页。"""

    def __init__(self, card, palette):
        super().__init__(card)
        self.hide()
        self.setTextFormat(Qt.PlainText)
        self.setWordWrap(True)
        self.setAlignment(Qt.AlignCenter)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.hide)
        self.apply_theme(palette)

    def apply_theme(self, palette):
        bg, fg = ("#f3f4f3", "#222423") if palette["dark"] else ("#242726", "#ffffff")
        self.setStyleSheet(
            f"background: {bg}; color: {fg}; border-radius: 10px; padding: 8px 14px; font-size: {int(palette['size'])}px;"
        )
        self.reposition()

    def reposition(self):
        if self.isHidden():
            return
        viewport = self.parentWidget()._stack.geometry()
        natural = self.fontMetrics().horizontalAdvance(self.text()) + 32
        width = max(1, min(natural, 440, viewport.width() - 32))
        self.resize(width, self.heightForWidth(width))
        self.move(viewport.center().x() - self.width() // 2, max(viewport.top(), viewport.bottom() - self.height() - 15))
        self.raise_()

    def show_message(self, text):
        if not text:
            self.hide()
            return
        # Servo 的实际输入控件延迟创建，提示出现时才可取得当前页面的代理。
        card = self.parentWidget()
        for surface in (card._shell, card._current_view()):
            if surface is not None:
                (surface.focusProxy() or surface).installEventFilter(self)
        self.setText(text)
        self.show()
        self.reposition()
        self.timer.start(3000)

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.MouseMove, QEvent.MouseButtonPress) and self.isVisible():
            if self.rect().contains(self.mapFromGlobal(event.globalPos())):
                self.hide()
        return False
