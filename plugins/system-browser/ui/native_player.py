"""平台视频控件和 WebView2 / WKWebView 原生桥。"""

import ctypes
import json
from pathlib import Path
import sys

from PyQt5.QtCore import Qt, QTimer, QUrl, pyqtSignal
from PyQt5.QtGui import QRegion, QWindow
from PyQt5.QtWidgets import QLabel, QVBoxLayout, QWidget

from .paths import data_dir


class _Controller:
    def __init__(self):
        self.dll = None
        self.ptr = None

    def open(self, hwnd, message):
        bundled = getattr(sys, "_MEIPASS", None)
        if bundled:
            directory = Path(bundled)
        else:
            import app
            directory = Path(app.__file__).resolve().parent.parent
        name = "libdrifox_browser_webview2.dylib" if sys.platform == "darwin" else "drifox_browser_webview2.dll"
        lib = ctypes.CDLL(str(directory / "native" / "bin" / name))
        ptr = ctypes.c_void_p
        for name, types, result in (
            ("player_create", [ctypes.c_ssize_t, ctypes.c_uint32, ctypes.c_char_p, ctypes.POINTER(ptr)], ptr),
            ("player_destroy", [ptr], None),
            ("player_events", [ptr], ptr),
            ("player_free_string", [ptr], None),
            ("player_command", [ptr, ctypes.c_char_p], ctypes.c_bool),
        ):
            fn = getattr(lib, name)
            fn.argtypes = types
            fn.restype = result
        self.dll = lib
        err = ptr()
        directory = data_dir() / "webview2"
        self.ptr = lib.player_create(hwnd, message, str(directory).encode(), ctypes.byref(err))
        if self.ptr is None:
            raise RuntimeError(self.take(err) if err else "WebView2 初始化失败")

    def take(self, ptr):
        try:
            return ctypes.string_at(ptr).decode("utf-8")
        finally:
            self.dll.player_free_string(ptr)

    def command(self, op, **args):
        return bool(self.ptr and self.dll.player_command(self.ptr, json.dumps({"op": op, **args}).encode()))

    def events(self):
        value = self.dll.player_events(self.ptr) if self.ptr else None
        return json.loads(self.take(value)) if value else ()

    def close(self):
        if self.ptr:
            ptr, self.ptr = self.ptr, None
            self.dll.player_destroy(ptr)


class NativePlayerView(QWidget):
    loadStarted = pyqtSignal()
    loadFinished = pyqtSignal(bool)
    titleChanged = pyqtSignal(str)
    urlChanged = pyqtSignal(QUrl)
    renderProcessTerminated = pyqtSignal(int, int)
    navigateRequested = pyqtSignal(QUrl)
    openLinkRequested = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._controller = self.create_controller()
        self._event_timer = QTimer(self)
        self._event_timer.setInterval(90)
        self._event_timer.timeout.connect(self._drain)
        self.destroyed.connect(self._controller.close)
        self._address = QUrl()
        self._title = ""
        self._zoom = 1.0
        self._next_id = 0
        self._callbacks = {}
        # WKWebView 首次提交文档前，wry 仅缓存脚本文本，会丢掉结果回调。
        self._first_document_ready = sys.platform != "darwin"
        self._waiting_scripts = []
        self._error_label = None
        self.setFocusPolicy(Qt.StrongFocus)
        self._surface = None
        if sys.platform in {"darwin", "win32"}:
            # Qt 管理独立视频子窗口的位置和显隐，工作台及兄弟控件继续走普通 QWidget。
            self._surface = QWindow()
            self._container = QWidget.createWindowContainer(self._surface, self)
            layout = QVBoxLayout(self)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.addWidget(self._container)
        else:
            self.setAttribute(Qt.WA_NativeWindow)

    def clip_popups(self, panels):
        if self._surface is None:
            return
        region = QRegion(self.rect())
        for panel in panels:
            if panel.isVisible():
                top_left = self.mapFromGlobal(panel.mapToGlobal(panel.rect().topLeft()))
                region -= QRegion(panel.rect().translated(top_left))
        if sys.platform == "darwin":
            # Cocoa 的窗口遮罩不能阻止 WKWebView 接收被遮住区域的点击。
            # 弹层与视频重叠期间收起子窗口，关闭后恢复同一播放页面。
            has_error = self._error_label is not None and not self._error_label.isHidden()
            self._container.setVisible(region == QRegion(self.rect()) and not has_error)
            return
        # Qt 的非原生菜单绘在主窗口上，留出这块区域才能显示并接收点击。
        if region.isEmpty():
            region = QRegion(-1, -1, 1, 1)
        elif region == QRegion(self.rect()):
            region = QRegion()
        if self._surface.mask() != region:
            self._surface.setMask(region)

    def create_controller(self):
        return _Controller()

    def setUrl(self, url):
        self._cancel_waiting_scripts()
        self._address = QUrl(url)
        try:
            if not self._controller.ptr:
                handle = self._surface.winId() if self._surface is not None else self.winId()
                self._controller.open(int(handle), 0)
                self._event_timer.start()
                self._resize_controller()
                self._controller.command("zoom", factor=self._zoom)
                self._controller.command("visible", value=self.isVisible())
                QTimer.singleShot(0, self._drain)
            if self._error_label is not None:
                self._error_label.hide()
                if self._surface is not None:
                    self._container.show()
            if not self._controller.command("load", url=url.toString(QUrl.FullyEncoded)):
                raise RuntimeError("网页导航失败")
        except (OSError, RuntimeError) as exc:
            self._show_error(str(exc))

    def _cancel_waiting_scripts(self):
        waiting, self._waiting_scripts = self._waiting_scripts, []
        for _, callback in waiting:
            if callback is not None:
                callback(None)

    def _show_error(self, message):
        self._cancel_waiting_scripts()
        if self._error_label is None:
            self._error_label = QLabel(self)
            self._error_label.setWordWrap(True)
            self._error_label.setTextFormat(Qt.PlainText)
            layout = self.layout() or QVBoxLayout(self)
            layout.addWidget(self._error_label)
        if self._surface is not None:
            self._container.hide()
        self._error_label.show()
        self._error_label.setText(f"系统视频播放器无法启动。可用工具栏在外部浏览器打开。\n{message}")
        self.loadFinished.emit(False)

    def _drain(self):
        for item in self._controller.events():
            event = item["event"]
            if event in ("started", "loaded"):
                if not self._first_document_ready:
                    self._first_document_ready = True
                    waiting, self._waiting_scripts = self._waiting_scripts, []
                    for source, callback in waiting:
                        self.runJavaScript(source, callback)
                url = QUrl(item["url"])
                if url.scheme() not in ("https", "http"):
                    continue
                self._address = url
                self.urlChanged.emit(url)
                if event == "started":
                    self.loadStarted.emit()
                else:
                    self.loadFinished.emit(True)
            elif event == "error":
                self._show_error(item["value"])
            elif event == "title":
                self._title = item["value"]
                self.titleChanged.emit(self._title)
            elif event == "result":
                callback = self._callbacks.pop(item["id"], None)
                if callback is not None:
                    callback(item["value"])
            elif event == "navigate":
                self.navigateRequested.emit(QUrl(item["url"]))
            elif event == "popup":
                self.openLinkRequested.emit(item["url"])

    def _resize_controller(self):
        ratio = self.devicePixelRatioF()
        self._controller.command("resize", width=round(self.width() * ratio), height=round(self.height() * ratio))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._resize_controller()

    def showEvent(self, event):
        super().showEvent(event)
        self._event_timer.setInterval(90)
        self._resize_controller()
        self._controller.command("visible", value=True)

    def hideEvent(self, event):
        self._event_timer.setInterval(750)
        self._controller.command("visible", value=False)
        super().hideEvent(event)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self._controller.command("focus")

    def runJavaScript(self, source, callback=None):
        if self._controller.ptr and not self._first_document_ready:
            self._waiting_scripts.append((source, callback))
            return
        request_id = 0
        if callback is not None:
            self._next_id += 1
            request_id = self._next_id
            self._callbacks[request_id] = callback
        if not self._controller.command("js", source=source, id=request_id) and callback is not None:
            self._callbacks.pop(request_id, None)
            callback(None)

    def setPageZoom(self, factor):
        self._zoom = factor
        self._controller.command("zoom", factor=factor)

    def url(self):
        return self._address

    def title(self):
        return self._title

    @property
    def can_go_back(self):
        return self._controller.command("can_back")

    @property
    def can_go_forward(self):
        return self._controller.command("can_forward")

    def reload(self):
        self._controller.command("reload")

    def back(self):
        self._controller.command("back")

    def forward(self):
        self._controller.command("forward")
