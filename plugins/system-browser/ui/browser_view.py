"""工作台浏览器的起始页、链接菜单和地址显示。"""

import re
import sys

from PyQt5.QtCore import Qt, QTimer, QUrl, pyqtSignal
from PyQt5.QtWidgets import QMenu
from PyQt5.QtWebChannel import QWebChannel

from app.plugins.sdk import WebView

from .start_page import BRIDGE_NAME, StartPageBridge


_PLAYER = {"win32": "webview2", "linux": "webkitgtk", "darwin": "wkwebview"}.get(sys.platform, "system-video")
_VIDEO_PATH = re.compile(r"^/(?:[a-z]{2}(?:-[A-Za-z]+)?/)?(?:video/|bangumi/play/)")


def is_video_page(url):
    return (
        sys.platform in {"win32", "linux", "darwin"}
        and url.scheme() in ("http", "https")
        and url.host().lower() in {"www.bilibili.com", "bilibili.com", "m.bilibili.com"}
        and bool(_VIDEO_PATH.match(url.path()))
    )


class BrowserView(WebView):
    openLinkRequested = pyqtSignal(str)
    saveLinkRequested = pyqtSignal(str)
    # 起始页工作台里的点击（常用站点/最近访问/搜索框回车）
    startPageRequested = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._start_url = QUrl()
        self._start_channel = None
        self._start_bridge = None
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._link_menu)
        self.urlChanged.connect(self._route_navigation)
        self.loadFinished.connect(self._explain_connection_error)
        self.controlWheel.connect(self._zoom_by_wheel)
        self.popupRequested.connect(self.openLinkRequested)
        self._page_fullscreen = False
        self._previous_window_state = None
        self.fullScreenChanged.connect(self._page_fullscreen_changed)
        self.loadStarted.connect(self._leave_page_fullscreen)
        self.renderProcessTerminated.connect(self._leave_page_fullscreen)

    def _page_fullscreen_changed(self, enabled):
        if enabled:
            if not self.isVisible():
                self.exitFullScreen()
            elif not self._page_fullscreen:
                self._page_fullscreen = True
                self._previous_window_state = self.window().windowState()
                self.window().showFullScreen()
        else:
            self._leave_page_fullscreen()

    def _leave_page_fullscreen(self, *_):
        if self._page_fullscreen:
            self._page_fullscreen = False
            self.exitFullScreen()
            self.window().setWindowState(self._previous_window_state)
            self._previous_window_state = None

    def hideEvent(self, event):
        self._leave_page_fullscreen()
        super().hideEvent(event)

    def _zoom_by_wheel(self, factor, _x, _y):
        self.setZoomFactor(max(0.25, min(5.0, self.zoomFactor() * factor)))

    def _explain_connection_error(self, _ok):
        if self._remote is not True or self.title() != "Error loading page":
            return
        self.page().runJavaScript("""
            (() => {
                const message = document.body?.firstElementChild;
                const prefix = "Could not load the requested page: ";
                if (message?.tagName !== "P" || !message.textContent.startsWith(prefix)) return;
                const reason = message.textContent.slice(prefix.length);
                document.title = "网页加载失败";
                message.textContent = "无法连接到 " + location.hostname + "。";
                const detail = document.createElement("p");
                detail.textContent = "请检查网络和代理连接后刷新。技术信息：" + reason;
                message.after(detail);
            })()
        """)

    def _route_navigation(self, url):
        if is_video_page(url) and self._remote != _PLAYER:
            QTimer.singleShot(0, lambda: self.setUrl(url) if self.url() == url and self._remote != _PLAYER else None)

    def _create_view(self, remote):
        if remote != _PLAYER:
            return super()._create_view(remote)
        if sys.platform == "linux":
            from .linux_player import LinuxPlayerView

            view = LinuxPlayerView(self)
        else:
            from .native_player import NativePlayerView

            view = NativePlayerView(self)
        view.navigateRequested.connect(self.setUrl)
        view.openLinkRequested.connect(self.openLinkRequested)
        view.setPageZoom(self._zoom)
        view.loadStarted.connect(self.loadStarted)
        view.loadFinished.connect(self.loadFinished)
        view.urlChanged.connect(self.urlChanged)
        view.titleChanged.connect(self.titleChanged)
        view.renderProcessTerminated.connect(self.renderProcessTerminated)
        self._layout.addWidget(view)
        self.setFocusProxy(view)
        return view

    def show_start_page(self, html):
        # 页内导航一律被 Servo 宿主拒绝（只放行文档自身 URL），
        # 起始页的所有跳转靠 WebChannel 回调 Python 再走 setUrl。
        if self._start_channel is None:
            self._start_channel = QWebChannel(self)
            self._start_bridge = StartPageBridge(self)
            self._start_bridge.navigate_requested.connect(self.startPageRequested)
            self._start_channel.registerObject(BRIDGE_NAME, self._start_bridge)
            self.page().setWebChannel(self._start_channel)
        self.setHtml(html)
        self._start_url = super().url()

    def is_start_page(self) -> bool:
        """当前文档是否为起始页（用于决定是否推送站点数据）。"""
        return bool(self._start_url.toString()) and super().url() == self._start_url

    def send_start_data(self, script: str):
        """向起始页推送站点数据；非起始页或页面未就绪时忽略。"""
        if self.is_start_page():
            self.page().runJavaScript(script)

    def display_url(self, url):
        return QUrl("about:blank") if url == self._start_url else url

    def url(self):
        return self.display_url(super().url())

    def setUrl(self, url):
        if is_video_page(url):
            self._select_view(_PLAYER).setUrl(url)
        elif url.scheme().lower() in {"http", "https", "file"} or url.toString() == "about:blank":
            super().setUrl(url)
        else:
            self.loadFinished.emit(False)

    def _link_menu(self, pos):
        origin = self.url()
        scale = self.zoomFactor()
        js = f"document.elementFromPoint({pos.x()/scale}, {pos.y()/scale})?.closest('a[href]')?.href"
        screen_pos = self.mapToGlobal(pos)

        def show_menu(href):
            if self.url() != origin or not isinstance(href, str) or QUrl(href).scheme() not in {"http", "https"}:
                return
            menu = QMenu(self)
            menu.setAttribute(Qt.WA_DeleteOnClose)
            menu.addAction("在新标签页中打开", lambda: self.openLinkRequested.emit(href))
            if self.receivers(self.saveLinkRequested):
                menu.addAction("链接另存为", lambda: self.saveLinkRequested.emit(href))
            menu.popup(screen_pos)

        self.page().runJavaScript(js, show_menu)
