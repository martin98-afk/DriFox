# -*- coding: utf-8 -*-
"""页面基类：插件只写内容，生命周期由基类管。

一个 Web 化 UI 插件 = 继承 `WebUIPage` + 同目录写 `view.js` / `view.css`：

    from .webui import WebUIPage

    class MyPage(WebUIPage):
        def rpc_list(self, keyword: str = "") -> dict:
            return {"items": self._query(keyword)}

        def build(self):
            self.emit("data", self.rpc_list(""))

只依赖 PyQt5 与 `drifox_zero.sdk`（`WebView` + 设计令牌），不 import 主程序内部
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
from PyQt5.QtWebChannel import QWebChannel
from PyQt5.QtWidgets import QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget
from loguru import logger

from drifox_zero.sdk import WebView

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
    _READY_TIMEOUT_MS = 8000
    _FRAME_TIMEOUT_MS = 5000
    _MAX_RECOVERY_ATTEMPTS = 2

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._view: WebView | None = None
        self._servo_view: Any = None
        self._recovery_placeholder: QWidget | None = None
        self._channel = None
        self._bridge: WebUIBridge | None = None
        self._ready = False
        self._loading = False
        self._pending_load = False
        self._pending_theme_refresh = False
        self._suspended = False
        self._recovery_attempts = 0
        self._recovery_pending = False
        self._frame_received = False
        self._script_cache: str | None = None
        self._style_cache: str | None = None
        self._suspend_timer = QTimer(self)
        self._suspend_timer.setSingleShot(True)
        self._suspend_timer.setInterval(self._VIEW_RETENTION_MS)
        self._suspend_timer.timeout.connect(self._suspend_view)
        self._ready_timer = QTimer(self)
        self._ready_timer.setSingleShot(True)
        self._ready_timer.setInterval(self._READY_TIMEOUT_MS)
        self._ready_timer.timeout.connect(self._on_ready_timeout)
        self._recovery_timer = QTimer(self)
        self._recovery_timer.setSingleShot(True)
        self._recovery_timer.timeout.connect(self._retry_view)
        self._frame_timer = QTimer(self)
        self._frame_timer.setSingleShot(True)
        self._frame_timer.setInterval(self._FRAME_TIMEOUT_MS)
        self._frame_timer.timeout.connect(self._on_frame_timeout)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self._layout = layout
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        # 与能力管理页一致：页面本体透明，底色由宿主卡片面板提供。
        self.setAttribute(Qt.WA_TranslucentBackground, True)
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
        self._clear_recovery_placeholder()
        factory = self.__dict__.get("context", {}).get("owner_factory")
        self._view = WebView(self, owner_factory=factory) if callable(factory) else WebView(self)
        servo_view = getattr(self._view, "_view", None)
        self._servo_view = servo_view
        if servo_view is not None:
            # 右键菜单由页面 JS 经 rpc_menu 弹 QMenu；Qt 的 QContextMenuEvent 若不拦，
            # ServoView 默认 ignore 会沿父链冒泡到宿主的 contextMenuEvent（历史侧栏
            # 右键时 TabPanel 会再叠一层「新建标签页/新建临时对话页」原生菜单）。
            servo_view.setContextMenuPolicy(Qt.PreventContextMenu)
            # 窗口最小化或收起时保留最后一帧，恢复期间避免闪白。
            servo_view._preserve_hidden_frame = True
            # 隐藏不立即暂停/释放帧映射（对齐消息卡片 CodeWebViewer）：
            # 立即 setFramesPaused(True) 会把 surface 缩到 1×1 并释放帧映射，
            # 恢复时要重建映射 + 重发 viewport + 等 Servo 重排，期间只画旧帧
            # （尺寸变了就露空白）；不暂停则隐藏期 resize 照常下发，帧始终跟随尺寸。
            servo_view._manage_hidden_frame_pause = False
            set_resize_interval = getattr(servo_view, "setResizeCoalescingInterval", None)
            if callable(set_resize_interval):
                # 不用 QTimer 合并视口：Windows 粗粒度定时器把 16ms 拉到 ~35ms 才发一次
                # resize（帧间隔 36ms，拖动慢一拍）。改为 resizeEvent 直接提交：_resize_page
                # 自带尺寸去重，Servo 端出帧前取最新视口（实测帧间隔 17~21ms、无积压）。
                set_resize_interval(0)
            # 指针离开控件时 Servo 不发 mouseleave（:hover/标题滑动会卡在最后一行）：
            # 离开时把指针挪到 kit.js 在页面左上角放的 1×1 无样式安全元素上清 hover。
            set_hover_safe = getattr(servo_view, "setHoverSafePoint", None)
            if callable(set_hover_safe):
                set_hover_safe(0.5, 0.5)
            frame_signal = getattr(servo_view, "framePresented", None)
            if frame_signal is not None:
                frame_signal.connect(self._on_frame_presented)
        self._layout.addWidget(self._view, 1)
        self._channel = QWebChannel(self)
        self._bridge = WebUIBridge(self)
        self._channel.registerObject(CHANNEL_OBJECT, self._bridge)
        self._view.page().setWebChannel(self._channel)
        self._view.loadFinished.connect(self._on_load_finished)
        self._view.renderProcessTerminated.connect(self._on_render_process_terminated)

    def _discard_view(self) -> None:
        # 替换桥接和 Servo 视图前先断开旧文档。
        self._ready_timer.stop()
        self._frame_timer.stop()
        self._frame_received = False
        self._loading = False
        self._pending_load = False
        view, self._view = self._view, None
        servo_view, self._servo_view = self._servo_view, None
        bridge, self._bridge = self._bridge, None
        channel, self._channel = self._channel, None
        if bridge is not None:
            bridge.reset()
            bridge.deleteLater()
        if channel is not None:
            channel.deleteLater()
        if servo_view is not None:
            try:
                servo_view.framePresented.disconnect(self._on_frame_presented)
            except (RuntimeError, TypeError, AttributeError):
                pass
        if view is None:
            return
        try:
            view.loadFinished.disconnect(self._on_load_finished)
        except (RuntimeError, TypeError):
            pass
        try:
            view.renderProcessTerminated.disconnect(self._on_render_process_terminated)
        except (RuntimeError, TypeError):
            pass
        try:
            self._layout.removeWidget(view)
            view.setParent(None)
            view.deleteLater()
        except RuntimeError:
            pass

    def _suspend_view(self) -> None:
        """保留期结束：暂停帧渲染并释放帧映射（保留 view 与文档状态）。

        旧实现销毁 view 回收内存，但切回时要重新建 Servo 视图 + load 文档 +
        握手 + 全量 data 推送，期间整块白屏（折叠侧栏/切页超过保留期最常见）。
        改为只 setFramesPaused(True)：释放帧映射（共享内存大头）并暂停渲染，
        文档/JS 状态保留，切回 setFramesPaused(False) 即可快速出新帧。
        """
        if self._suspended or self._view is None:
            return
        self._suspend_timer.stop()
        if self._window_minimized():
            # 窗口最小化期间不暂停：恢复显示时直接复用最后一帧
            return
        self._suspended = True
        servo_view = self._servo_view
        if servo_view is not None:
            try:
                servo_view.setFramesPaused(True)
            except RuntimeError:
                pass

    def _resume_view(self) -> None:
        """切回：恢复帧渲染；view 已被销毁（异常恢复路径）时才重建文档"""
        self._suspend_timer.stop()
        if not self._suspended:
            return
        self._recovery_timer.stop()
        self._recovery_pending = False
        self._suspended = False
        if self._view is None:
            self._create_view()
            self.load()
            return
        servo_view = self._servo_view
        if servo_view is not None:
            try:
                servo_view.setFramesPaused(False)
            except RuntimeError:
                pass

    def _recover_view(self, reason: str) -> None:
        # 文档加载、握手或渲染失败后重建页面。
        if self._view is None or self._recovery_pending:
            return
        self._ready = False
        self._suspended = True
        self._discard_view()
        if self._recovery_attempts >= self._MAX_RECOVERY_ATTEMPTS:
            logger.error(f"[WebUI] 页面恢复失败，达到重试上限: {reason}")
            self._show_recovery_placeholder()
            return
        self._recovery_attempts += 1
        logger.warning(f"[WebUI] 页面恢复中（{self._recovery_attempts}/{self._MAX_RECOVERY_ATTEMPTS}）: {reason}")
        if not self.isVisible():
            return
        self._recovery_pending = True
        self._recovery_timer.start(180 * self._recovery_attempts)

    def _retry_view(self) -> None:
        self._recovery_pending = False
        if not self._suspended or not self.isVisible():
            return
        self._suspended = False
        self._create_view()
        self.load()

    def _show_recovery_placeholder(self) -> None:
        if self._recovery_placeholder is not None:
            return
        placeholder = QWidget(self)
        layout = QVBoxLayout(placeholder)
        layout.addStretch(1)
        message = QLabel("历史会话页面加载失败", placeholder)
        message.setAlignment(Qt.AlignCenter)
        retry = QPushButton("重试", placeholder)
        retry.clicked.connect(self._retry_from_placeholder)
        layout.addWidget(message, 0, Qt.AlignHCenter)
        layout.addWidget(retry, 0, Qt.AlignHCenter)
        layout.addStretch(1)
        self._layout.addWidget(placeholder, 1)
        self._recovery_placeholder = placeholder

    def _clear_recovery_placeholder(self) -> None:
        placeholder, self._recovery_placeholder = self._recovery_placeholder, None
        if placeholder is None:
            return
        self._layout.removeWidget(placeholder)
        placeholder.setParent(None)
        placeholder.deleteLater()

    def _retry_from_placeholder(self, _checked: bool = False) -> None:
        self._recovery_attempts = 0
        self._resume_view()

    def _on_ready_timeout(self) -> None:
        if not self._ready and self._view is not None:
            self._recover_view("页面握手超时")

    def _on_frame_presented(self) -> None:
        self._frame_received = True
        self._frame_timer.stop()

    def _start_frame_watchdog(self) -> None:
        if self._ready and self._view is not None and self.isVisible() and not self._frame_received:
            self._frame_timer.start()

    def _on_frame_timeout(self) -> None:
        if self._ready and self._view is not None and self.isVisible() and not self._frame_received:
            self._recover_view("页面就绪后没有收到画面")

    def _on_render_process_terminated(self, status: int, exit_code: int) -> None:
        if self._view is not None:
            self._recover_view(f"Servo 渲染进程退出 status={status} code={exit_code}")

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
        # 文档用当前 tokens 重新生成，无需再补刷
        self._pending_theme_refresh = False
        if self._bridge is not None:
            self._bridge.reset()
        self._frame_timer.stop()
        self._frame_received = False
        self._ready_timer.start()
        self._view.setHtml(self.document())

    def _on_load_finished(self, ok: bool) -> None:
        self._loading = False
        if not ok:
            self._recover_view("文档加载失败")
            return
        if self._pending_load:
            self._pending_load = False
            self.load()

    def showEvent(self, event):  # noqa: N802 - Qt 回调
        super().showEvent(event)
        self._resume_view()
        # 不重置 _frame_received：最小化/折叠恢复时 Servo 保留最后一帧不重绘
        # （_preserve_hidden_frame），framePresented 不会再来；重置会让 watchdog
        # 5s 后误判「没有收到画面」→ 销毁重建 → 白屏/卡顿。只有从未出过帧的
        # 新文档（load 时已置 False）才需要 watchdog。
        if self._ready and not self._frame_received:
            QTimer.singleShot(0, self._start_frame_watchdog)

    def _window_minimized(self) -> bool:
        try:
            win = self.window()
            return bool(win is not None and win.isMinimized())
        except RuntimeError:
            return False

    def hideEvent(self, event):  # noqa: N802 - Qt 回调
        self._frame_timer.stop()
        super().hideEvent(event)
        # 窗口最小化不是切页：保留 view，恢复时直接显示最后一帧，
        # 不走挂起销毁 → 重建 load 的白屏重载
        if self._window_minimized():
            self._suspend_timer.stop()
            return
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
        """主题/字号变更：只改写 CSS 变量，不重建文档（不闪、不重启管道）

        页面尚未握手（加载中 / view 挂起）时置脏，等 on_ready 补刷；
        挂起期 view 重建走 load() 会用最新 tokens 重新生成文档。
        """
        if not self._ready:
            self._pending_theme_refresh = True
            return
        self._apply_theme_js()

    def _apply_theme_js(self) -> None:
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
        self._ready_timer.stop()
        self._recovery_attempts = 0
        self._recovery_pending = False
        self._ready = True
        if self._pending_theme_refresh:
            self._pending_theme_refresh = False
            self._apply_theme_js()
        self.build()
        self._start_frame_watchdog()

    def build(self) -> None:
        """页面（重新）就绪后同步状态；子类覆盖"""
