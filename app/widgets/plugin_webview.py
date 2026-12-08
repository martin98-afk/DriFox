"""插件 WebView。宿主生成的本地页和 HTTP(S) 网页使用各自的 Servo 进程。"""

from html import escape
import re

from PyQt5.QtCore import QObject, Qt, QUrl, pyqtSignal
from PyQt5.QtWidgets import QVBoxLayout, QWidget

from app.widgets.servo_view import ServoView


class WebPage(QObject):
    def runJavaScript(self, source, callback=None):
        self.parent()._view.runJavaScript(source, callback)

    def toHtml(self, callback):
        self.runJavaScript("document.documentElement.outerHTML", callback)

    def toPlainText(self, callback):
        self.runJavaScript("document.body?.innerText ?? ''", callback)


class WebView(QWidget):
    loadStarted = pyqtSignal()
    loadFinished = pyqtSignal(bool)
    urlChanged = pyqtSignal(QUrl)
    titleChanged = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.StrongFocus)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._remote = False
        self._view = self._create_view(False)
        self._page = WebPage(self)

    def _create_view(self, remote):
        view = ServoView(self, remote=remote)
        view.loadStarted.connect(self.loadStarted)
        view.loadFinished.connect(self.loadFinished)
        view.urlChanged.connect(self.urlChanged)
        view.titleChanged.connect(self.titleChanged)
        self._layout.addWidget(view)
        self.setFocusProxy(view)
        return view

    def _select_view(self, remote):
        if remote != self._remote:
            old = self._view
            old.loadStarted.disconnect(self.loadStarted)
            old.loadFinished.disconnect(self.loadFinished)
            old.urlChanged.disconnect(self.urlChanged)
            old.titleChanged.disconnect(self.titleChanged)
            self._layout.removeWidget(old)
            old.hide()
            old.deleteLater()
            self._view = self._create_view(remote)
            self._remote = remote
            if old.title():
                self.titleChanged.emit("")
        return self._view

    def page(self):
        return self._page

    def setHtml(self, html, baseUrl=QUrl()):
        if not baseUrl.isEmpty():
            base = '<base href="' + escape(bytes(baseUrl.toEncoded()).decode("ascii"), quote=True) + '">'
            head = re.search(r"<head(?:\s[^>]*)?>", html, flags=re.IGNORECASE)
            if head:
                html = html[: head.end()] + base + html[head.end() :]
            else:
                start = re.match(r"\s*(?:<!doctype[^>]*>\s*)?(?:<html(?:\s[^>]*)?>\s*)?", html, flags=re.IGNORECASE)
                index = start.end() if start else 0
                html = html[:index] + base + html[index:]
        self._select_view(False).setHtml(html or "<!doctype html><html></html>")

    def setUrl(self, url):
        remote = url.scheme() in {"http", "https"} or (url.toString() == "about:blank" and self._remote)
        self._select_view(remote).setUrl(url)

    def load(self, url):
        self.setUrl(url)

    def reload(self):
        self._view.reload()

    def title(self):
        return self._view.title()

    def url(self):
        return self._view.url()
