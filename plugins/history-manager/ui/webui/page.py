# -*- coding: utf-8 -*-
"""页面基类：插件只写内容，生命周期由基类管。

一个 Web 化 UI 插件 = 继承 `WebUIPage` + 同目录写 `view.js` / `view.css`：

    from .webui import WebUIPage

    class MyPage(WebUIPage):
        def rpc_list(self, keyword: str = "") -> dict:
            return {"items": self._query(keyword)}

        def build(self):
            self.emit("data", self.rpc_list(""))

只依赖 PyQt5 与 `app.plugins.sdk`（`WebView` + 设计令牌），不 import 主程序内部
模块，所以主程序重构不会波及。

**生命周期与性能**

- view 隐藏即暂停出帧（`WebView` 自带：Servo surface 缩到 1×1，不再回传像素）。
- 隐藏超过 `_VIEW_RETENTION_MS` 后销毁 view，只留 Python 状态；切回重建。
  实测每个网页页常驻 20~100MB，切走不回收的话逛一圈就吃掉几百 MB。
- 整页由 Web 内滚，宿主高度不随文档长度变化。

**RPC 分发**：`rpc_<method>(**args)` 优先，找不到交给子类覆盖的 `rpc(method, args)`
兜底。异常统一转成错误结果回到 JS，Promise 不会悬空。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from PyQt5.QtCore import QTimer, Qt
from PyQt5.QtGui import QPalette
from PyQt5.QtWebChannel import QWebChannel
from PyQt5.QtWidgets import QSizePolicy, QVBoxLayout, QWidget
from loguru import logger

from app.plugins.sdk import WebView

from . import kit_css, kit_js, tokens
from .bridge import CHANNEL_OBJECT, WebUIBridge

# 与设置页同一条 CSP：禁外链、禁子框架，脚本与样式只允许内联
_CSP = (
    '<meta http-equiv="Content-Security-Policy" content="'
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "img-src data:; form-action 'none'; base-uri 'none';\">"
)

class WebUIPage(QWidget):
    """插件 Web 页基类。

    子类可覆盖：

    - ``script`` / ``style``：页面自己的 JS / CSS；留空则读子类所在目录的
      ``view.js`` / ``view.css``
    - ``build()``：页面（重新）握手完成后同步状态，此时才可 ``emit``
    - ``rpc_<method>(**args)`` / ``rpc(method, args)``：JS 侧 ``drifox.rpc`` 的落点
    """

    script: str = ""
    style: str = ""
    # 切走后保留 view 的时长：快速返回可复用，超时销毁以回收 20~100MB
    _VIEW_RETENTION_MS = 8000

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._view: WebView | None = None
        self._channel = None
        self._bridge: WebUIBridge | None = None
        self._ready = False
        self._loading = False
        self._pending_load = False
        self._suspended = False
        self._script_cache: str | None = None
        self._style_cache: str | None = None
        self._suspend_timer = QTimer(self)
        self._suspend_timer.setSingleShot(True)
        self._suspend_timer.setInterval(self._VIEW_RETENTION_MS)
        self._suspend_timer.timeout.connect(self._suspend_view)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self._layout = layout
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMinimumHeight(0)
        self._create_view()
        self.load()

    @property
    def view(self) -> WebView | None:
        """当前视图；挂起期与保留期结束后为 None"""
        return self._view

    # ── 文档 ──────────────────────────────────────────────

    def _module_dir(self) -> Path | None:
        """子类模块所在目录（view.js / view.css 的默认位置）"""
        module = sys.modules.get(type(self).__module__)
        source = getattr(module, "__file__", None)
        return Path(source).parent if source else None

    def _read_asset(self, name: str, override: str) -> str:
        if override:
            return override
        base = self._module_dir()
        if base is None:
            return ""
        path = base / name
        if not path.is_file():
            return ""
        try:
            return path.read_text(encoding="utf8")
        except OSError as e:  # noqa: BLE001 - 资源读不到只降级为空，不让页面起不来
            logger.warning(f"[WebUI] 读取 {path} 失败: {e}")
            return ""

    def _page_script(self) -> str:
        if self._script_cache is None:
            self._script_cache = self._read_asset("view.js", self.script)
        return self._script_cache

    def _page_style(self) -> str:
        if self._style_cache is None:
            self._style_cache = self._read_asset("view.css", self.style)
        return self._style_cache

    def document(self) -> str:
        return (
            '<!DOCTYPE html><html style="color-scheme:' + tokens.color_scheme() + '"><head>'
            + _CSP
            + '<meta charset="utf-8">'
            + '<style id="theme">' + tokens.theme_block() + "</style>"
            + "<style>" + kit_css.STYLE + "\n" + self._page_style() + "</style></head><body>"
            + '<main id="root"></main>'
            + '<script src="qrc:///qtwebchannel/qwebchannel.js"></script>'
            + "<script>" + kit_js.SCRIPT + "\n" + self._page_script() + "</script>"
            + "</body></html>"
        )

    # ── view 生命周期 ─────────────────────────────────────

    def _create_view(self) -> None:
        self._paint_page_background()
        self._view = WebView(self)
        servo_view = getattr(self._view, "_view", None)
        if servo_view is not None:
            # 历史面板在窗口最小化时保留最后一帧，恢复期间避免闪白。
            servo_view._preserve_hidden_frame = True
        self._layout.addWidget(self._view, 1)
        # WebView 内部还有一层 ServoView：它才是首帧前真正露白的那层，
        # 只给外层 QWidget 铺色挡不住它。两层都要铺。
        self._paint_widget(self._view)
        self._paint_widget(getattr(self._view, "_view", None))
        self._channel = QWebChannel(self)
        self._bridge = WebUIBridge(self)
        self._channel.registerObject(CHANNEL_OBJECT, self._bridge)
        self._view.page().setWebChannel(self._channel)
        self._view.loadFinished.connect(self._on_load_finished)

    @staticmethod
    def _paint_widget(widget) -> None:
        """给单个 widget 铺页面底色（None / 已销毁时静默跳过）。

        **必须同时设** ``Window`` 与 ``backgroundRole()``：只设后者时
        QWidget 在 AutoFillBackground 之前仍用 palette 的 Window 画底，
        打开页面会闪一下浅色（实测 #efefef）。两者都设后首帧即主题色。
        """
        if widget is None:
            return
        try:
            color = tokens.page_qcolor()
            widget.setAutoFillBackground(True)
            widget.setAttribute(Qt.WA_OpaquePaintEvent, True)
            palette = widget.palette()
            palette.setColor(QPalette.Window, color)
            palette.setColor(widget.backgroundRole(), color)
            widget.setPalette(palette)
        except RuntimeError:
            pass

    def _paint_page_background(self) -> None:
        """用页面底色铺满自身与内部两层 WebView，遮住 Servo 首帧前的空窗。

        `ServoView.paintEvent` 在首帧到达前不画任何东西，露出 Qt 默认背景（白）
        —— 打开页面会闪一下白。而 `WebView` 内部还有一层 `ServoView`，
        只铺外层挡不住它，必须逐层铺。
        """
        self._paint_widget(self)
        if self._view is not None:
            self._paint_widget(self._view)
            self._paint_widget(getattr(self._view, "_view", None))

    def _suspend_view(self) -> None:
        """保留期结束：销毁 view 回收内存，只留 Python 状态"""
        if self._suspended or self._view is None:
            return
        self._suspend_timer.stop()
        self._suspended = True
        self._ready = False
        self._loading = False
        self._pending_load = False
        view, self._view = self._view, None
        self._bridge = None
        self._channel = None
        try:
            view.setParent(None)
            view.deleteLater()
        except RuntimeError:
            pass

    def _resume_view(self) -> None:
        """切回：重建 view 并重载文档"""
        self._suspend_timer.stop()
        if not self._suspended:
            return
        self._suspended = False
        self._create_view()
        self.load()

    def load(self) -> None:
        """加载文档；加载中再调用则排队，等当前文档落地后再发

        `setHtml` 会先删上一份临时文档再挂新的。同一帧连发两次，第一份在
        Servo 读完之前就被删掉，页面直接报 "Opening file failed"。
        """
        if self._loading:
            self._pending_load = True
            return
        if self._view is None:
            return
        self._loading = True
        self._ready = False
        if self._bridge is not None:
            self._bridge.reset()
        self._view.setHtml(self.document())

    def _on_load_finished(self, _ok: bool) -> None:
        self._loading = False
        if self._pending_load:
            self._pending_load = False
            self.load()

    def showEvent(self, event):  # noqa: N802 - Qt 回调
        super().showEvent(event)
        self._resume_view()

    def hideEvent(self, event):  # noqa: N802 - Qt 回调
        super().hideEvent(event)
        if not self._suspended:
            self._suspend_timer.start()

    # ── Python → JS ───────────────────────────────────────

    def run_js(self, script: str) -> None:
        """执行页面脚本（view 已销毁时静默跳过）"""
        view = self._view
        if view is None:
            return
        try:
            view.page().runJavaScript(script)
        except RuntimeError:
            pass

    def emit(self, event: str, payload: Any = None) -> None:
        """向页面推事件；同轮次同名事件只保留最后一份"""
        if self._bridge is not None:
            self._bridge.emit(event, payload)

    def refresh_style(self) -> None:
        """主题/字号变更：只改写 CSS 变量，不重建文档（不闪、不重启管道）"""
        self._paint_page_background()
        self.run_js(f"window.__applyTheme && window.__applyTheme({json.dumps(tokens.theme_block())})")

    # ── JS → Python ───────────────────────────────────────

    def rpc(self, method: str, args: dict) -> Any:
        """RPC 分发：``rpc_<method>`` 优先，找不到交给子类覆盖的本方法"""
        if method.startswith("_"):
            raise LookupError(f"未注册的 RPC 方法: {method}")
        handler = getattr(self, "rpc_" + method, None)
        if handler is None:
            raise LookupError(f"未注册的 RPC 方法: {method}")
        return handler(**args)

    def on_ready(self) -> None:
        """页面握手完成（由 bridge 调用）；子类覆盖 ``build`` 而非本方法"""
        if self._ready:
            return
        self._ready = True
        self.build()

    def build(self) -> None:
        """页面（重新）就绪后同步状态；子类覆盖"""
