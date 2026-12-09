"""插件 WebView。宿主生成的本地页和 HTTP(S) 网页使用各自的 Servo 进程。"""

from html import escape
import re

from PyQt5 import sip
from PyQt5.QtCore import QObject, Qt, QUrl, pyqtSignal
from PyQt5.QtWidgets import QVBoxLayout, QWidget

from app.widgets.servo_view import ServoView


class WebHistory(QObject):
    def canGoBack(self):
        return self.parent()._view.can_go_back

    def canGoForward(self):
        return self.parent()._view.can_go_forward

    def back(self):
        self.parent().back()

    def forward(self):
        self.parent().forward()


class WebPage(QObject):
    def __init__(self, view):
        super().__init__(view)
        self._channel = None
        self._transport = None

    def webChannel(self):
        if self._channel is not None and sip.isdeleted(self._channel):
            self._channel = None
        return self._channel

    def setWebChannel(self, channel, worldId=0):
        if worldId != 0:
            raise ValueError("Servo WebChannel 仅支持主世界")
        if self.webChannel() is not channel:
            self.disconnect_document()
            self._channel = channel

    def disconnect_document(self):
        transport, self._transport = self._transport, None
        if transport is not None and not sip.isdeleted(transport):
            transport.bind_document(QUrl())
            if channel := self.webChannel():
                channel.disconnectFrom(transport)
            transport.deleteLater()

    def bind_document(self, view):
        from app.widgets.servo_channel import LocalDocumentTransport

        channel = self.webChannel()
        if channel is not None:
            self._transport = LocalDocumentTransport(view, channel, "__drifoxConnectChannel")
            self._transport.setParent(view)
            self._transport.bind_document(view.url())

    def runJavaScript(self, source, callback=None):
        self.parent()._view.runJavaScript(source, callback)

    def history(self):
        return self.parent().history()

    def setZoomFactor(self, factor):
        self.parent().setZoomFactor(factor)

    def zoomFactor(self):
        return self.parent().zoomFactor()

    def toHtml(self, callback):
        self.runJavaScript("document.documentElement.outerHTML", callback)

    def toPlainText(self, callback):
        self.runJavaScript("document.body?.innerText ?? ''", callback)

    def getCookies(self, url, callback):
        """读取该地址的 cookie（含 HttpOnly）。回调收到 [{name, value, domain, path}] 或 None。

        仅对 HTTP(S) 页面有意义：本地文档视图使用独立进程，没有 cookie。
        """
        self.parent()._view.getCookies(QUrl(url), callback)


class WebView(QWidget):
    supportsLocalHtmlChannel = True
    loadStarted = pyqtSignal()
    loadFinished = pyqtSignal(bool)
    urlChanged = pyqtSignal(QUrl)
    titleChanged = pyqtSignal(str)
    renderProcessTerminated = pyqtSignal(int, int)
    controlWheel = pyqtSignal(float, float, float)
    popupRequested = pyqtSignal(str)

    def __init__(self, parent=None, *, storage_dir=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.StrongFocus)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._remote = False
        self._zoom = 1.0
        self._storage_dir = storage_dir
        self._history = WebHistory(self)
        self._view = self._create_view(False)
        self._page = WebPage(self)

    def _create_view(self, remote):
        view = ServoView(self, remote=remote, storage_dir=self._storage_dir)
        view.setPageZoom(self._zoom)
        view.controlWheel.connect(self.controlWheel)
        view.popupRequested.connect(self.popupRequested)
        view.loadStarted.connect(self.loadStarted)
        view.loadFinished.connect(self.loadFinished)
        view.urlChanged.connect(self.urlChanged)
        view.titleChanged.connect(self.titleChanged)
        view.renderProcessTerminated.connect(self.renderProcessTerminated)
        self._layout.addWidget(view)
        self.setFocusProxy(view)
        return view

    def _select_view(self, remote):
        if remote != self._remote:
            self._page.disconnect_document()
            old = self._view
            old.loadStarted.disconnect(self.loadStarted)
            old.loadFinished.disconnect(self.loadFinished)
            old.urlChanged.disconnect(self.urlChanged)
            old.titleChanged.disconnect(self.titleChanged)
            old.renderProcessTerminated.disconnect(self.renderProcessTerminated)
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
        self._page.disconnect_document()
        channel = self._page.webChannel()
        prefix = ""
        if channel is not None:
            from app.utils.web_channel_client import web_channel_script

            # 页面解析期间 Qt 客户端可立即握手，当前文档加载成功后再送给宿主。
            prefix = """<script>(() => {
                const pending = [];
                const transport = {send: message => pending.push(message)};
                window.qt = {webChannelTransport: transport};
                window.__drifoxConnectChannel = host => {
                    host.onmessage = event => transport.onmessage?.(event);
                    transport.send = host.send;
                    pending.splice(0).forEach(host.send);
                };
            })();</script>"""
            # 放在页面首段脚本前，使 head 中先声明的 CSP 同样约束启动脚本。
            first_script = re.search(r"<script\b", html, flags=re.IGNORECASE)
            offset = first_script.start() if first_script else len(html)
            html = html[:offset] + prefix + html[offset:]
            prefix = ""
            html = re.sub(
                r"""<script\s+src=["']qrc:///qtwebchannel/qwebchannel\.js["']\s*>\s*</script>""",
                lambda _: "<script>" + web_channel_script() + "</script>", html, flags=re.IGNORECASE,
            )
        if not baseUrl.isEmpty():
            base = '<base href="' + escape(bytes(baseUrl.toEncoded()).decode("ascii"), quote=True) + '">'
            prefix = base + prefix
        if prefix:
            head = re.search(r"<head(?:\s[^>]*)?>", html, flags=re.IGNORECASE)
            if head:
                html = html[: head.end()] + prefix + html[head.end() :]
            else:
                start = re.match(r"\s*(?:<!doctype[^>]*>\s*)?(?:<html(?:\s[^>]*)?>\s*)?", html, flags=re.IGNORECASE)
                index = start.end() if start else 0
                html = html[:index] + prefix + html[index:]
        view = self._select_view(False)
        view.setHtml(html or "<!doctype html><html></html>")
        if channel is not None:
            self._page.bind_document(view)

    def setUrl(self, url):
        self._page.disconnect_document()
        remote = url.scheme() in {"http", "https"} or (url.toString() == "about:blank" and self._remote)
        self._select_view(remote).setUrl(url)

    def load(self, url):
        self.setUrl(url)

    def history(self):
        return self._history

    def back(self):
        self._view.back()

    def forward(self):
        self._view.forward()

    def setZoomFactor(self, factor):
        if 0.25 <= factor <= 5.0 and self._zoom != factor:
            self._zoom = float(factor)
            self._view.setPageZoom(self._zoom)

    def zoomFactor(self):
        return self._zoom

    def reload(self):
        self._view.reload()

    def title(self):
        return self._view.title()

    def url(self):
        return self._view.url()
