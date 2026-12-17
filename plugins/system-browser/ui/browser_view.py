"""工作台浏览器的起始页、链接菜单和地址显示。"""

import re
import sys
from pathlib import Path

from PyQt5.QtCore import Qt, QTimer, QUrl, pyqtSignal

from app.plugins.sdk import WebView

from .paths import profile_dir


_PAGE_COMPAT_SCRIPT = Path(__file__).with_name("page_compat.js").read_text(encoding="utf-8")
_PLAYER = {"win32": "webview2", "linux": "webkitgtk", "darwin": "wkwebview"}.get(sys.platform, "system-video")
_VIDEO_PATH = re.compile(r"^/(?:[a-z]{2}(?:-[A-Za-z]+)?/)?(?:video/|bangumi/play/)")

def _browser_owner(remote):
    """远程页挂系统浏览器专用持久宿主（登录态跨会话保留），本地页沿用插件宿主。"""
    from app.widgets.servo_view import browser_servo_owner, plugin_servo_owner

    if not remote:
        return plugin_servo_owner(remote=False)
    return browser_servo_owner(profile_dir())


def is_video_page(url):
    return (
        sys.platform in {"win32", "linux", "darwin"}
        and url.scheme() in ("http", "https")
        and url.host().lower() in {"www.bilibili.com", "bilibili.com", "m.bilibili.com"}
        and bool(_VIDEO_PATH.match(url.path()))
    )


class BrowserView(WebView):
    openLinkRequested = pyqtSignal(str)
    linkMenuRequested = pyqtSignal(str, int, int)

    def __init__(self, parent=None, *, private=False):
        super().__init__(parent, isolated=private, owner_factory=None if private else _browser_owner)
        self.page().setUserContent(scripts=[_PAGE_COMPAT_SCRIPT], remote=True)
        self._start_url = QUrl()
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

    def show_start_page(self):
        # 起始页由外层 Web 文档绘制。标签仅持有空文档，永远不绑定控制通道。
        self.setHtml("<!doctype html><title>新标签页</title>")
        self._start_url = super().url()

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
        js = f"document.elementFromPoint({pos.x() / scale}, {pos.y() / scale})?.closest('a[href]')?.href"
        screen_pos = self.mapToGlobal(pos)

        def show_menu(href):
            if self.url() != origin or not isinstance(href, str) or QUrl(href).scheme() not in {"http", "https"}:
                return
            point = self.mapFromGlobal(screen_pos)
            self.linkMenuRequested.emit(href, point.x(), point.y())

        self.page().runJavaScript(js, show_menu)
