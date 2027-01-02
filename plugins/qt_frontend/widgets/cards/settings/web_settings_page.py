# -*- coding: utf-8 -*-
"""设置页的 Servo 渲染区块（设置页 Web 化试点）。

页面用 schema 声明，`_document()` 生成 HTML；配置读写与动作经 QWebChannel
（复用 `LocalDocumentTransport`）回 Python。迁一张设置页只需要写 schema，
不碰 HTML 拼装。

schema 形状::

    {
        "sections": [
            {"title": "分区标题", "rows": [
                {"type": "switch", "key": "auto_check_update",
                 "title": "自动检查更新", "desc": "启动时自动检测新版本"},
                {"type": "button", "action": "check_update",
                 "title": "手动检查更新", "desc": "点击按钮检查新版本", "label": "检查"},
            ]},
        ]
    }

宿主约定：区块自身高度跟随内容（JS 回报 -> setFixedHeight），外层滚动交给
SystemCardFrame 的 ScrollArea。内容高度超过 Servo 单帧纹理/面积上限时
（外观页主题墙实测 17019px），区块压回一屏并改为区块内滚动，避免
WebRender 创建超大表面直接 panic。
"""

from __future__ import annotations

import json
import time
from typing import Any, Callable

from PyQt5.QtCore import QEvent, QObject, QPoint, QRect, Qt, QTimer, pyqtSignal, pyqtSlot
from PyQt5.QtGui import QColor, QPainter
from PyQt5.QtWebChannel import QWebChannel
from PyQt5.QtWidgets import QAbstractScrollArea, QVBoxLayout, QWidget
from loguru import logger

from ....utils.scroll_tuning import scroll_wheel_to
from ....utils.web_channel_client import web_channel_script
from ....utils.web_icons import icon_css, icon_url
from ...servo_channel import LocalDocumentTransport
from ...servo_view import ServoView, chat_servo_owner
from ...web_title_bar import install_web_title_bar

_CSP = (
    "<meta http-equiv=\"Content-Security-Policy\" content=\""
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "img-src data:; form-action 'none'; base-uri 'none';\">"
)


def _css_surface() -> str:
    """卡片内容区实底色（与 SystemCardFrame._apply_content_surface 同源）

    页面本体透明（共享宿主只接受透明文档），这个色只用于需要与背景形成
    对比的控件（如开启态开关的滑块）。
    """
    from ....utils.design_tokens import Colors, opaque_surface_color

    try:
        color = opaque_surface_color(
            fg=Colors.CARD_BG.format(alpha=255), alpha=230, backdrop=Colors.CONTENT_BG
        )
        return color.name()
    except Exception as e:  # noqa: BLE001 - 取色失败退主题面板色，不至于黑屏
        logger.warning(f"[WebSettings] 内容区取色失败: {e}")
        return "#212126"


def _theme_css() -> str:
    """当前主题 -> :root 变量（键名与主题 colors 段一致）"""
    from ....utils.design_tokens import Animations, BorderRadius, Colors, current_theme

    theme = current_theme()
    knob = _knob_color()
    motion = Animations.motion_enabled()
    pairs = (
        ("--hover-ms", f"{Animations.HOVER_MS if motion else 0}ms"),
        ("--press-ms", f"{Animations.PRESS_MS if motion else 0}ms"),
        ("--reorder-ms", f"{Animations.EXPAND_MS if motion else 0}ms"),
        ("--surface", _css_surface()),
        ("--panel", theme.get("card_bg_solid", "rgba(33,33,38,250)")),
        ("--border", theme.get("border", "#3d3d3d")),
        ("--border-strong", theme.get("border_accent", "#f59e0b")),
        ("--text", theme.get("text_primary", "#ffffff")),
        ("--text-secondary", theme.get("text_secondary", "rgba(255,255,255,.5)")),
        ("--text-muted", theme.get("text_muted", "rgba(255,255,255,.35)")),
        ("--accent", theme.get("accent", "#f59e0b")),
        ("--switch-knob", knob),
        ("--primary-add-icon", icon_url("add", knob)),
        ("--hover", theme.get("hover_bg", "rgba(255,255,255,.08)")),
        ("--selected", theme.get("selected_bg", "rgba(255,255,255,.14)")),
        # 细项区底色：深色主题用微亮、浅色主题用微暗，都是「下沉一层」的语义
        ("--sunken", "rgba(255, 255, 255, .035)" if _is_dark() else "rgba(0, 0, 0, .03)"),
        ("--ok", Colors.SUCCESS),
        ("--warn", Colors.WARNING),
        ("--danger", Colors.ERROR),
    )
    body = "; ".join(f"{k}: {v}" for k, v in pairs)
    css = f":root {{ {body}; {BorderRadius.CSS_VARS} }}"
    # 内嵌页面的媒体查询未必能读到宿主的辅助功能偏好。
    if not Animations.motion_enabled():
        css += (
            "\n#root *, #root *::before, #root *::after {"
            " transition-duration: 0s !important; animation: none !important; }"
            "#root .action:active, #root .switch:active::after { transform: none; }"
            "#root .switch[aria-checked=true]:active::after {"
            " transform: translateX(calc(var(--switch-w) - var(--switch-h))); }"
        )
    return css


def _knob_color() -> str:
    """开关滑块色：accent 很亮（如纯白主题）时用深色滑块，否则白色

    轨道跟 accent 走，滑块必须和轨道拉开明度差，否则整个开关糊成一块。
    """
    from ....utils.design_tokens import current_theme

    accent = str(current_theme().get("accent", "#f59e0b")).strip().lstrip("#")
    if len(accent) == 3:
        accent = "".join(c * 2 for c in accent)
    try:
        r, g, b = int(accent[0:2], 16), int(accent[2:4], 16), int(accent[4:6], 16)
    except (ValueError, IndexError):
        return "#ffffff"
    return "#1b1c20" if 0.2126 * r + 0.7152 * g + 0.0722 * b > 200 else "#ffffff"


def _font_css() -> str:
    """用户字号/字体 -> body 对齐 QWidget 的文字基准"""
    from ....utils.design_tokens import _get_global_font, scale_font_size

    # Qt 的系统字体名在网页中可能不可用，显式提供中英文无衬线后备字体。
    family = json.dumps(_get_global_font(), ensure_ascii=False)
    return (
        f"body {{ font-family: {family}, 'PingFang SC', 'Microsoft YaHei', sans-serif;"
        f" font-size: {scale_font_size(13)}px; }}"
    )


def _is_dark() -> bool:
    """当前生效深浅（决定 color-scheme，原生 select/滚动条跟着走）"""
    from ....dependencies import base_settings

    try:
        return not bool(base_settings().ui_light_mode.value)
    except Exception:  # noqa: BLE001 - 配置未就绪时按深色兜底
        return True


def _document(
    schema: dict,
    *,
    extra_style: str = "",
    extra_script: str = "",
    auto_connect: bool = True,
) -> str:
    """按 schema 里出现的行类型拼装样式与脚本（各页模块自注册渲染器）"""
    from .web_pages import build_document_parts

    scheme = "dark" if _is_dark() else "light"
    style, script = build_document_parts(schema)
    if not auto_connect:
        # 专用脚本需要先覆盖 connectSettings，再由它发起唯一的通道连接。
        # 否则通用脚本会在 extra_script 加载前渲染空状态并覆盖页面占位。
        script = script.replace(
            "if (window.qt && qt.webChannelTransport) window.connectSettings(qt.webChannelTransport);",
            "",
        )
    return (
        "<!DOCTYPE html><html data-scheme=\"" + scheme + "\" style=\"color-scheme:" + scheme + "\"><head>"
        + _CSP
        + '<meta charset="utf-8">'
        + '<style id="theme">'
        + _theme_css()
        + "\n"
        + _font_css()
        + "</style>"
        + "<style>"
        + icon_css(style + extra_style)
        + style + "\n" + extra_style
        + "</style></head><body>"
        + '<main id="root"></main>'
        + "<script>" + web_channel_script() + "</script>"
        + "<script>"
        + script + "\n" + extra_script
        + "</script>"
        + "</body></html>"
    )


def _committed_height_for(content: int, cap: int, viewport: int) -> tuple[int, bool]:
    """内容高度 → (提交高度, 是否改为区块内滚动)

    超过 Servo 单帧纹理上限时必须把视图压回一屏，让网页自己滚；
    否则 WebRender 创建超大表面会直接 panic。
    """
    if content > cap:
        return max(320, int(viewport) - 4), True
    return int(content), False


class _WheelForwarder(QObject):
    """把 ServoView 上的滚轮/触摸板事件转给外层滚动区。

    Web 区块高度贴合内容，页面自身永远不可滚；不转发的话 wheel 被
    ServoView accept，外层 ScrollArea 的接管器收不到，整页只剩滚轮能用、
    触摸板滑不动（实测：更新页因为下方还有 QWidget 卡片所以正常）。

    例外：下拉菜单展开时滚轮一律留给页面。转给外层会触发 QScrollArea
    滚动 + ServoView 重绘，Servo 侧弹出层被重置，菜单直接消失。
    """

    def __init__(self, view: QWidget, page: "SettingsWebPage"):
        super().__init__(view)
        self._view = view
        self._page = page
        # 超长页面改为区块内滚动时置 False：wheel 留给 Servo 自己滚文档
        self.enabled = True

    def eventFilter(self, obj, event):  # noqa: N802 - Qt 回调
        if not self.enabled or event.type() != QEvent.Wheel:
            return False
        if self._page.menu_open:
            return False
        area = self._outer_area()
        if area is None:
            return False
        return scroll_wheel_to(area, event)

    def _outer_area(self) -> QAbstractScrollArea | None:
        widget = self._view.parentWidget()
        while widget is not None:
            if isinstance(widget, QAbstractScrollArea):
                return widget
            widget = widget.parentWidget()
        return None


class SettingsPageBridge(QObject):
    """JS -> Python 通道：读状态、写配置、触发动作、回报高度"""

    def __init__(self, page: "SettingsWebPage"):
        super().__init__(page)
        self._page = page

    def _active(self) -> bool:
        from PyQt5 import sip

        # deleteLater 前旧文档仍可投递事件，桥接对象只服务于创建它的这一页。
        return (
            not sip.isdeleted(self) and not sip.isdeleted(self._page) and getattr(self._page, "_bridge", self) is self
        )

    @pyqtSlot(result=str)
    def state(self) -> str:
        try:
            return json.dumps(self._page.snapshot(), ensure_ascii=False)
        except Exception as e:  # noqa: BLE001 - JS 侧按空状态兜底
            logger.warning(f"[WebSettings] 状态序列化失败: {e}")
            return "{}"

    @pyqtSlot(str, str)
    def setValue(self, key: str, value: str) -> None:
        if self._active():
            self._page.apply_value(key, value)

    @pyqtSlot(str)
    def invoke(self, action: str) -> None:
        if self._active():
            self._page.run_action(action)

    @pyqtSlot(str, result=str)
    def pluginIndex(self, key: str) -> str:
        """细项搜索索引：首次搜索时按需构建（全量枚举约 400ms，不能进首屏）"""
        try:
            return json.dumps(self._page.index_payload(key), ensure_ascii=False)
        except Exception as e:  # noqa: BLE001 - 索引失败退化为只搜插件/组件名
            logger.warning(f"[WebSettings] 搜索索引构建失败: {e}")
            return "{}"

    @pyqtSlot(str, str, result=str)
    def detail(self, key: str, name: str) -> str:
        """技能等条目的详情（HTML + 文件清单）"""
        try:
            return json.dumps(self._page.detail_payload(key, name), ensure_ascii=False)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[WebSettings] 读取详情失败 {key}:{name}: {e}")
            return json.dumps({"error": "读取失败"}, ensure_ascii=False)

    @pyqtSlot(str, str, str, result=str)
    def detailFile(self, key: str, name: str, rel: str) -> str:
        """详情内单个文件内容"""
        try:
            return json.dumps(self._page.file_payload(key, name, rel), ensure_ascii=False)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[WebSettings] 读取文件失败 {key}:{name}:{rel}: {e}")
            return json.dumps({"error": "读取失败"}, ensure_ascii=False)


    @pyqtSlot(int)
    def reportHeight(self, height: int) -> None:
        if self._active():
            self._page.commit_height(height)

    @pyqtSlot(int)
    def setScrollTop(self, y: int) -> None:
        """内滚页面持续上报 scrollTop（切走重建后据此恢复）"""
        if self._active():
            self._page._inner_scroll_top = max(0, int(y))

    @pyqtSlot(bool)
    def setMenuOpen(self, opened: bool) -> None:
        """下拉展开时 wheel 一律留给页面，不转给外层

        转给外层会让 QScrollArea 滚动、ServoView 重绘，Servo 的弹出层随之
        被重置，表现为「滚一下下拉就没了」。菜单开着时页面不滚是可接受的。
        """
        if self._active():
            self._page.menu_open = bool(opened)

    @pyqtSlot(float, result=str)
    def menuSpace(self, inner_height: float) -> str:
        """外层滚动区可视顶/底在 getBoundingClientRect 同坐标系下的范围（CSS px）"""
        return json.dumps(
            self._page.compute_menu_space(float(inner_height)), ensure_ascii=False
        )


class SettingsWebPage(QWidget):
    """一张设置页的 Servo 渲染区块。

    schema 提供静态结构，``values_provider`` 返回当前配置快照，
    ``writers`` 把 key 映射到写配置回调，``actions`` 映射动作名到回调。
    """

    documentLoaded = pyqtSignal(bool)
    _CHANNEL_OBJECT = "settings"
    _CONNECT_FUNCTION = "connectSettings"
    _VIEW_RETENTION_MS = 8000
    _RENDERER_START_MS = 10000
    _FIRST_CONTENT_MS = 2000
    _viewport_scroll = False

    def __init__(
        self,
        schema: dict,
        *,
        values_provider: Callable[[], dict[str, Any]],
        writers: dict[str, Callable[..., None]],
        actions: dict[str, Callable[..., None]] | None = None,
        index_providers: dict[str, Callable[[], Any]] | None = None,
        detail_providers: dict[str, Callable[[str], Any]] | None = None,
        file_providers: dict[str, Callable[[str, str], Any]] | None = None,
        defer_load: bool = False,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._schema = schema
        self._values_provider = values_provider
        self._writers = writers
        self._actions = actions or {}
        self._index_providers = index_providers or {}
        self._detail_providers = detail_providers or {}
        self._file_providers = file_providers or {}
        self._committed_height = 0
        self._content_height = 0
        # 这份内容高度是按哪个宽度量出来的。宽度变了它就成了过期值：
        # 撑出去只会留一截空白，还逼 Servo 合成与内容不符的大表面
        # （实测桥回执 53ms -> 1170ms）。等 JS 回报新宽度下的高度再提交。
        self._content_width = 0
        self._width_sync_pending = False
        self._deferred_height: tuple[int, int] | None = None
        self._height_timer = QTimer(self)
        self._height_timer.setSingleShot(True)
        self._height_timer.timeout.connect(self._flush_deferred_height)
        self._inner_scroll = False
        self._applying_height = False
        self._hooked_viewport = None
        self.menu_open = False
        self._last_inner_h = 0.0
        self._menu_space_timer = QTimer(self)
        self._menu_space_timer.setSingleShot(True)
        self._menu_space_timer.setInterval(40)
        self._menu_space_timer.timeout.connect(self.push_menu_space)
        self._loading = False
        self._waiting_for_renderer = False
        self._pending_load = False
        # 切走后短暂保留 view：快速返回可复用，超时后销毁以回收资源
        self._suspended = False
        # resume 占位：切回时先保持上次高度，避免首帧（空文档）把布局抽扁
        self._placeholder_height = 0
        self._placeholder_timer = QTimer(self)
        self._placeholder_timer.setSingleShot(True)
        self._placeholder_timer.timeout.connect(self._on_placeholder_timeout)
        self._load_retried = False
        self._load_stalled = False
        self._resume_until = 0.0
        self._watched_scroll_area: QAbstractScrollArea | None = None
        self._suspend_timer = QTimer(self)
        self._suspend_timer.setSingleShot(True)
        self._suspend_timer.setInterval(self._VIEW_RETENTION_MS)
        self._suspend_timer.timeout.connect(self._suspend_view)
        # 滚动位置：切走时记住，切回重建后恢复（外层滚动条 + 内滚 scrollTop）
        self._saved_scroll = 0
        self._saved_inner_scroll = 0
        self._inner_scroll_top = 0
        self._scroll_restore = None
        self._search_target = ""

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self._layout = layout

        self.setAttribute(Qt.WA_TranslucentBackground, True)
        if defer_load:
            # 复用切页挂起后的恢复路径，首显前更新的 schema 只加载一次。
            self._suspended = True
            self._view = self._wheel_forwarder = None
            self._waiting_for_content = False
        else:
            self._create_view()
            self.load()

    def prepare_view(self) -> None:
        """隐藏期预热，未真正显示的页面同样遵循保留时限。"""
        if not self.isVisible():
            self._resume_view()
            self._suspend_timer.start()

    def _create_view(self) -> None:
        """建 Servo view + 通道（首次构造与 resume 共用）"""
        # 复用全应用共享的 Servo 宿主（与聊天正文同一个进程），不再为设置页
        # 单开进程。chat_servo_owner 在 DRIFOX_SHARED_SERVO=0 时返回 None，
        # 此时 ServoView 自动退回独立进程。
        # 冷启动和未测高就挂起的页面都需要非零首屏，避免合成 1px 的空帧。
        # _apply_height 后续会同时替换上下限，短页仍可缩小。
        if not self._placeholder_height:
            self.setMinimumHeight(320)
        self._waiting_for_content = True
        self._view = ServoView(self, transparent=True, chat_owner=chat_servo_owner(self))
        # 加载时一次安装。外滚由下方事件过滤器先消费，内滚和能力页才送进 DOM。
        self._view.enableDocumentWheel()
        self._view.framePresented.connect(self._on_initial_frame)
        self._layout.addWidget(self._view, 1)
        self._wheel_forwarder = _WheelForwarder(self._view, self)
        self._view.installEventFilter(self._wheel_forwarder)
        install_web_title_bar(self._view)

        # 通道、传输和桥与本次视图一起回收，外层设置页可能在整个进程内复用。
        self._channel = QWebChannel(self._view)
        self._bridge = SettingsPageBridge(self)
        self._bridge.setParent(self._channel)
        self._channel.registerObject(self._CHANNEL_OBJECT, self._bridge)
        self._transport = LocalDocumentTransport(self._view, self._channel, self._CONNECT_FUNCTION)
        self._view.loadStarted.connect(self._on_load_started)
        self._view.loadFinished.connect(self._on_load_finished)

    def _on_initial_frame(self) -> None:
        # JS 测高可能先测到空容器（实测 20px），随后的合成帧仍全透明。
        # 等到软件帧真正带内容再交接，原生表面保持原有帧到达契约。
        if self._content_height and self.sender() is self._view and self._initial_content_ready():
            self._finish_placeholder()

    def _initial_content_ready(self) -> bool:
        view = self._view
        return view is not None and view.initial_frame_has_ink() is not False

    def _on_placeholder_timeout(self) -> None:
        if self._content_height:
            # 静态页可能先送达最终帧、后回报高度；检查保留帧而非无条件撤占位。
            if self._initial_content_ready():
                self._finish_placeholder()
            elif self._waiting_for_content and self.isVisible():
                self._load_stalled = True
                self.update()
            return
        if not self._waiting_for_content or self._view is None or not self.isVisible():
            return
        if self._waiting_for_renderer or self._load_retried:
            # 宿主尚未开始加载文档时，重启最后一个视图也会中断共享进程的冷启动。
            self._load_stalled = True
            self.update()
            return
        if self._loading:
            # 仅重建未完成载入的本地文档。已经可交互的页面不能重置输入和展开状态。
            self._suspend_view()
            self._load_retried = True
            self._resume_view()
        else:
            self._load_retried = True
            self._placeholder_timer.start(self._FIRST_CONTENT_MS)
            self._request_height()

    def _finish_placeholder(self) -> None:
        if self._waiting_for_content and self._view is not None:
            self._placeholder_timer.stop()
            self._waiting_for_content = False
            self._load_stalled = False
            self._view.framePresented.disconnect(self._on_initial_frame)
            self.update()
            # 占位期间保留可读的最小高度；退出当前渲染回调后再按实际高度收缩。
            QTimer.singleShot(0, self._apply_height)

    def paintEvent(self, event):  # noqa: N802 - Qt 回调
        super().paintEvent(event)
        if not self._waiting_for_content or self._suspended or self.width() < 160:
            return
        # 在透明网页下绘制静态占位，不加控件、动效计时器或额外的布局。
        ink = QColor("#ffffff" if _is_dark() else "#0f172a")
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        # 骨架不表示空页，直接说明正在加载；文字仍走原来的首帧交接。
        ink.setAlpha(170)
        painter.setPen(ink)
        status = "正在加载设置…"
        if self._load_stalled:
            if self._content_height:
                status = "设置内容正在渲染…"
            else:
                status = "设置组件启动较慢，稍后会自动显示" if self._waiting_for_renderer else "设置页暂未响应，切换页面后可重试"
        painter.drawText(QRect(16, 0, self.width() - 32, 30), Qt.AlignLeft | Qt.AlignVCenter, status)
        painter.setPen(Qt.NoPen)
        for i, y in enumerate((34, 114, 194)):
            ink.setAlpha(13)
            painter.setBrush(ink)
            painter.drawRoundedRect(8, y, self.width() - 16, 70, 10, 10)
            ink.setAlpha(27)
            painter.setBrush(ink)
            painter.drawRoundedRect(24, y + 16, min(94 + i * 18, self.width() // 3), 12, 6, 6)
            painter.drawRoundedRect(24, y + 40, min(200 - i * 16, self.width() // 2), 9, 4, 4)
        painter.end()

    def _suspend_view(self) -> None:
        """保留期结束后销毁 Servo view，只留 schema 与回调

        实测每个网页子页常驻 20~100MB（servo 宿主专用工作集），切走不回收；
        设置页有 12 个子页，全逛一遍可吃掉 500MB+。切页时卸掉 view，
        回来 resume 重建（约 300ms）。
        """
        if self._suspended or self._view is None:
            return
        self._suspend_timer.stop()
        self._placeholder_timer.stop()
        self._height_timer.stop()
        self._menu_space_timer.stop()
        self._waiting_for_content = False
        self._load_retried = False
        self._load_stalled = False
        self.menu_open = False
        self._suspended = True
        self._loading = False
        self._waiting_for_renderer = False
        self._pending_load = False
        self._placeholder_height = self._committed_height or self._placeholder_height
        self._committed_height = 0
        self._content_height = 0
        self._deferred_height = None
        # 上次滚动位置尚未交给新文档时，重试不能用占位页的零位置覆盖它。
        area = self._outer_area()
        if area is not None and self._scroll_restore is None:
            self._saved_scroll = area.verticalScrollBar().value()
        self._saved_inner_scroll = self._inner_scroll_top or self._saved_inner_scroll
        view = self._view
        channel, transport = self._channel, self._transport
        self._view = None
        self._transport = None
        self._bridge = None
        self._channel = None
        self._wheel_forwarder = None
        try:
            if channel is not None and transport is not None:
                channel.disconnectFrom(transport)
            view.shutdownRenderer()
            view.setParent(None)
            view.deleteLater()
        except RuntimeError:
            pass
        self.setFixedHeight(0)

    def _resume_view(self) -> None:
        """切回：重建 view 并重载当前 schema"""
        self._suspend_timer.stop()
        if not self._suspended:
            self._sync_render_visibility()
            return
        self._suspended = False
        self._resume_until = time.monotonic() + 1.0
        self._inner_scroll_top = 0
        self._scroll_restore = self._saved_scroll
        if self._placeholder_height:
            self.setFixedHeight(self._placeholder_height)
        self._create_view()
        self.load()
        self._sync_render_visibility()

    def _watch_scroll_area(self) -> None:
        area = self._outer_area()
        if area is self._watched_scroll_area:
            return
        previous = self._watched_scroll_area
        if previous is not None:
            bar_old = previous.verticalScrollBar()
            bar_old.valueChanged.disconnect(self._sync_render_visibility)
            bar_old.rangeChanged.disconnect(self._reveal_search_target)
            for sig in (bar_old.valueChanged, bar_old.rangeChanged):
                try:
                    sig.disconnect(self._schedule_menu_space)
                except (TypeError, RuntimeError):
                    pass
        self._watched_scroll_area = area
        if area is not None:
            bar = area.verticalScrollBar()
            bar.valueChanged.connect(self._sync_render_visibility)
            bar.valueChanged.connect(self._schedule_menu_space)
            bar.rangeChanged.connect(self._schedule_menu_space)
            bar.rangeChanged.connect(self._reveal_search_target)

    def _sync_render_visibility(self, *_args) -> None:
        """暂停视口外设置页的帧更新，进入视口后恢复。"""
        view = self._view
        if view is None or self._suspended:
            return
        area = self._watched_scroll_area
        visible = self.isVisible()
        if visible and area is not None:
            viewport = area.viewport()
            page_rect = QRect(self.mapTo(viewport, QPoint(0, 0)), self.size())
            visible = page_rect.intersects(viewport.rect())
        view.setFramesPaused(not visible)
        if self._waiting_for_content and not self._content_height:
            if not visible:
                self._placeholder_timer.stop()
            elif not self._load_stalled and not self._placeholder_timer.isActive():
                timeout = self._RENDERER_START_MS if self._waiting_for_renderer else self._FIRST_CONTENT_MS
                self._placeholder_timer.start(timeout)

    def _run_js(self, script: str) -> None:
        """执行页面脚本（view 已销毁时静默跳过）"""
        view = self._view
        if view is None:
            return
        try:
            view.runJavaScript(script)
        except RuntimeError:
            pass

    # ── 数据 ──────────────────────────────────────────────

    def snapshot(self) -> dict:
        return {"sections": self._schema.get("sections", []), "values": self._values_provider()}

    def apply_value(self, key: str, value: str) -> None:
        """写入配置；``"*"`` 是通配入口，用于 ``前缀:参数`` 这类动态键"""
        writer = self._writers.get(key)
        if writer is None:
            writer = self._writers.get("*")
            if writer is None:
                logger.warning(f"[WebSettings] 未注册的配置键: {key}")
                return
            try:
                writer(key, value)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[WebSettings] 写入 {key} 失败: {e}")
            return
        try:
            writer(value)
        except Exception as e:  # noqa: BLE001 - 写配置失败不回滚 UI 里的开关会误导
            logger.warning(f"[WebSettings] 写入 {key} 失败: {e}")

    def run_action(self, action: str) -> None:
        """执行动作；``"*"`` 是通配入口，用于 ``prefix:参数`` 这类动态动作名"""
        handler = self._actions.get(action)
        if handler is None:
            handler = self._actions.get("*")
            if handler is None:
                logger.warning(f"[WebSettings] 未注册的动作: {action}")
                return
            try:
                handler(action)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[WebSettings] 动作 {action} 失败: {e}")
            return
        try:
            handler()
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[WebSettings] 动作 {action} 失败: {e}")

    # ── 渲染 ──────────────────────────────────────────────

    def load(self) -> None:
        """加载文档；加载中再调用则排队，等当前文档落地后再发

        ServoView.setHtml 会先删上一份临时文档再挂新的。同一帧连发两次
        （切主题时配置信号与显式重建各来一次），第一份文档在 Servo 读完
        之前就被删掉，页面直接报 "Opening file failed"。
        """
        if self._loading:
            self._pending_load = True
            return
        if self._view is None:
            return
        self._loading = True
        self._waiting_for_renderer = self._waiting_for_content
        self._view.setHtml(self.document())
        url = self._view.url()
        if url.isEmpty():
            self._waiting_for_renderer = False
        self._transport.bind_document(url)

    def document(self) -> str:
        return _document(self._schema)

    def _on_load_started(self) -> None:
        if self._view is None or self.sender() is not self._view or not self._waiting_for_renderer:
            return
        # 首次启动宿主时多个视图一起等。文档真正开始加载后再计正文超时，避免反复销毁冷启动进度。
        self._waiting_for_renderer = False
        if self._load_stalled:
            self._load_stalled = False
            self.update()
            self._sync_render_visibility()
        elif not self._content_height and self._placeholder_timer.isActive():
            self._placeholder_timer.start(self._FIRST_CONTENT_MS)

    def _on_load_finished(self, ok: bool) -> None:
        if self._view is None or self.sender() is not self._view:
            return
        self._on_load_started()
        self._loading = False
        if self._saved_inner_scroll and self._view is not None:
            # 内滚页面：重建后恢复到切走时的 scrollTop
            self._run_js(f"window.__restoreScroll && window.__restoreScroll({int(self._saved_inner_scroll)})")
            self._saved_inner_scroll = 0
        if self._pending_load:
            self._pending_load = False
            self.load()
            return
        if not ok:
            self._finish_placeholder()
        self.documentLoaded.emit(bool(ok))

    def reload(self) -> None:
        """重载页面（结构变化后由宿主调用；主题刷新走 refresh_style）"""
        self.load()

    def set_writers(self, writers: dict) -> None:
        """替换写入表（曲目/选项数量随 schema 变化时同步）"""
        self._writers = writers

    def set_schema(self, schema: dict) -> None:
        """整体替换 schema 并重载（结构本身变了：分区增减、行数变化）"""
        self._schema = schema
        # 重载会丢内滚位置，把当前 scrollTop 交给加载完成后的恢复逻辑。
        if self._inner_scroll_top:
            self._saved_inner_scroll = self._inner_scroll_top
        self.load()

    def push_row(self, row: dict, function: str) -> bool:
        """按 key 就地替换 schema 里的一行并增量推送；页面未就绪时返回 False

        已加载的页面只调页面内更新函数，不重建文档（setHtml 会闪一帧）；
        schema 同步替换，保证后续 snapshot 与切回重建拿到新数据。
        """
        key = row.get("key")
        if not key:
            return False
        replaced = False
        for section in self._schema.get("sections", []):
            rows = section.get("rows", [])
            for index, existing in enumerate(rows):
                if existing.get("key") == key:
                    rows[index] = row
                    replaced = True
                    break
            if replaced:
                break
        if not replaced:
            return False
        if self._view is None or self._loading or self._suspended:
            return False
        self.call_js(function, key, row)
        return True

    def set_options(self, key: str, options: list) -> None:
        """替换下拉选项并重载，适用于插件增减等低频变化。"""
        changed = False
        for section in self._schema.get("sections", []):
            for row in section.get("rows", []):
                if row.get("key") == key:
                    row["options"] = options
                    changed = True
        if changed:
            self.load()

    def refresh_style(self) -> None:
        """主题/字号变更：只推送新的 CSS 变量，不重建文档

        setHtml 会换临时文件、重启解析并闪一帧；变量改写的成本只有一次
        runJavaScript，视觉上与 QWidget 卡片的刷新同时完成。
        """
        css = json.dumps(_theme_css() + "\n" + _font_css())
        scheme = "dark" if _is_dark() else "light"
        self._run_js(f"window.__applyTheme && window.__applyTheme({css}, {json.dumps(scheme)})")

    def push_value(self, key: str, value: Any) -> None:
        """把某个键的权威值推回页面（写配置失败或开关被回滚时用）

        界面上的开关在点击瞬间就翻过去了，配置侧若拒绝（平台不支持、UAC
        取消），必须把它拉回来，否则用户以为改成功了。
        """
        self._run_js(
            f"window.__setValue && window.__setValue({json.dumps(key)}, {json.dumps(value)})"
        )

    def push_values(self, values: dict) -> None:
        """批量回推权威值（云同步/多窗口状态对齐）"""
        self._run_js(
            f"window.__setValues && window.__setValues({json.dumps(values, ensure_ascii=False)})"
        )

    def index_payload(self, key: str) -> Any:
        """按行键构建搜索索引（懒调用，结果由 JS 侧缓存）"""
        provider = self._index_providers.get(key)
        return provider() if provider is not None else {}

    def detail_payload(self, key: str, name: str) -> Any:
        """按行键取条目详情（技能内容 + 文件清单）"""
        provider = self._detail_providers.get(key)
        return provider(name) if provider is not None else {}

    def file_payload(self, key: str, name: str, rel: str) -> Any:
        """按行键取详情内单个文件内容"""
        provider = self._file_providers.get(key)
        return provider(name, rel) if provider is not None else {}

    def set_children(self, key: str, children: list) -> None:
        """回填插件组件列表的懒加载细项"""
        self._run_js(
            "window.__setPluginChildren && window.__setPluginChildren("
            f"{json.dumps(key)}, {json.dumps(children, ensure_ascii=False)})"
        )

    def set_status(self, key: str, text: str) -> None:
        """更新只读状态文本"""
        self._run_js(
            f"window.__setStatus && window.__setStatus({json.dumps(key)}, {json.dumps(text)})"
        )

    def set_badge(self, key: str, text: str, tone: str = "off") -> None:
        """更新状态徽章（开关联动时用）"""
        self._run_js(
            "window.__setBadge && window.__setBadge("
            f"{json.dumps(key)}, {json.dumps(text)}, {json.dumps(tone)})"
        )

    def clear_search_target(self) -> None:
        self._search_target = ""
        self._run_js("window.__clearSettingSearch && window.__clearSettingSearch()")

    def reveal_setting(self, key: str) -> None:
        """首开等页面回报高度，已打开时立即定位。"""
        self._search_target = key
        self._reveal_search_target()

    def _reveal_search_target(self) -> None:
        from PyQt5 import sip

        key, view = self._search_target, self._view
        if not key or view is None or not self._committed_height or not self.isVisible():
            return

        # 首次显示时，Servo 已送达内容高度，Qt 外层滚动范围可能要下一帧才生效。
        # 等 rangeChanged 再定位，避免 setValue 被旧范围钳制到页首。
        height = self._committed_height
        outer = self._outer_area()
        if outer is not None and not self._inner_scroll:
            if height > outer.viewport().height() + outer.verticalScrollBar().maximum():
                return

        def center(fraction):
            if sip.isdeleted(self) or view is not self._view or self._search_target != key or not self.isVisible():
                return
            if self._committed_height != height or not isinstance(fraction, (float, int)):
                return
            self._search_target = ""
            area = self._outer_area()
            if area is None or self._inner_scroll:
                return
            viewport = area.viewport()
            offset = view.mapTo(viewport, QPoint()).y() + round(fraction * view.height()) - viewport.height() // 2
            bar = area.verticalScrollBar()
            bar.setValue(bar.value() + offset)

        inner = json.dumps(self._inner_scroll)
        # 展开折叠分区会同步改变分母（正文高度），新高度回执却可能晚于定位回调。
        # 只接收和本次 Qt 布局匹配的比例，其余由测高和滚动范围更新后重新定位。
        view.runJavaScript(
            f"""(() => {{
                const fraction = window.__revealSetting?.({json.dumps(key)}, {inner});
                if (fraction == null) return null;
                const height = document.getElementById('root').getBoundingClientRect().height;
                if (Math.ceil(height) !== {self._content_height}) {{
                    window.__reportHeightNow?.();
                    return null;
                }}
                return fraction;
            }})()""",
            center,
        )

    def call_js(self, function: str, *args: Any) -> None:
        """调用页面上的全局函数（增量更新专用，参数按 JSON 序列化）"""
        payload = json.dumps(list(args), ensure_ascii=False)
        self._run_js(f"window.{function} && window.{function}.apply(null, {payload})")

    def set_list_playing(self, list_key: str, index: int) -> None:
        """把紧凑列表里第 index 项标成「正在播放」"""
        self._run_js(
            f"window.__setListPlaying && window.__setListPlaying({json.dumps(list_key)}, {int(index)})"
        )

    def update_theme_sections(self, *, options: list | None, music: dict | None) -> None:
        """同步主题墙及其后的可选音乐区。保留其余分区，挂起的页面恢复时直接读取新快照。"""
        sections = self._schema["sections"]
        index = next(i for i, sec in enumerate(sections) if any(r.get("key") == "theme_style" for r in sec["rows"]))
        start = index + 1
        end = start
        if start < len(sections) and any(r.get("key") == "music_tracks" for r in sections[start]["rows"]):
            end += 1
        sections[start:end] = [music] if music else []
        if options is not None:
            start = index
            sections[index]["rows"][0]["options"] = options
        if self._view is not None:
            changed = sections[start : index + 1 + int(music is not None)]
            self.call_js("__updateThemeSections", start, end - start, changed, self._values_provider())

    def set_swatch_image(self, key: str, value: str, image: str) -> None:
        self.set_swatch_images(key, [value], image)

    def set_swatch_images(self, key: str, values: list[str], image: str) -> None:
        """同一张图只向 Servo 传一次。旧页面沿用单项接口，重载仍从 schema 读到全部预览。"""
        if not values:
            return
        targets = set(values)
        for section in self._schema.get("sections", []):
            for row in section.get("rows", []):
                if row.get("key") != key:
                    continue
                for option in row.get("options", []):
                    if option.get("value") in targets:
                        option["image"] = image
        if len(values) == 1:
            self._run_js(
                "window.__setSwatchImage && window.__setSwatchImage("
                f"{json.dumps(key)}, {json.dumps(values[0])}, {json.dumps(image)})"
            )
            return
        self._run_js(
            "((key, values, image) => {"
            "if (window.__setSwatchImage) for (const value of values) window.__setSwatchImage(key, value, image);"
            f"}})({json.dumps(key)}, {json.dumps(values)}, {json.dumps(image)})"
        )

    def set_row_desc(self, key: str, desc: str) -> None:
        """更新某一行的说明文字（播放中等瞬时状态，不写配置）"""
        self._run_js(
            f"window.__setRowDesc && window.__setRowDesc({json.dumps(key)}, {json.dumps(desc)})"
        )

    def set_action_state(self, action: str, busy: bool, label: str = "") -> None:
        """切换某个动作按钮的忙碌态（长任务期间禁用并改文案）"""
        self._run_js(
            "window.__setActionState && window.__setActionState("
            f"{json.dumps(action)}, {'true' if busy else 'false'}, {json.dumps(label)})"
        )

    def commit_height(self, height: int) -> None:
        """内容高度回报：不超 Servo 单帧纹理上限，超出则改为区块内滚动

        外观页这类超长页面（主题墙）实测可达 17019px，超过 WebRender
        16384px 的物理纹理上限会直接把宿主 panic 成错误页。
        """
        content = max(0, int(height))
        if content <= 0:
            return
        # 同高度的回报也会使之前排队的小高度失效。
        self._deferred_height = None
        if content == self._content_height and self.width() == self._content_width:
            return
        remaining = self._resume_until - time.monotonic()
        if self._placeholder_height and content < self._placeholder_height and remaining > 0:
            # 恢复时旧高度只是占位。真实内容变短后，JS 去重可能不会再上报。
            self._defer_height(content, int(remaining * 1000) + 30)
            return
        if content < 80 and self._content_height >= 80:
            # 空文档/半渲染高度：先给完整内容一个覆盖它的机会。
            self._defer_height(content, 300)
            return
        self._commit_measurement(content)

    def _defer_height(self, content: int, delay: int) -> None:
        self._deferred_height = (content, self.width())
        self._height_timer.start(delay)

    def _flush_deferred_height(self) -> None:
        pending, self._deferred_height = self._deferred_height, None
        if pending is None:
            return
        content, width = pending
        if width != self.width():
            self._request_height()
            return
        self._commit_measurement(content)

    def _commit_measurement(self, content: int) -> None:
        if not self._content_height and self._waiting_for_content:
            # 静态页偶尔先送达最终帧、后回报高度，此后不再重绘。
            self._placeholder_timer.start(500)
        self._placeholder_height = 0
        self._content_height = content
        self._content_width = self.width()
        self._apply_height()
        if self.__dict__.get("_search_target"):
            self._reveal_search_target()

    def _outer_area(self) -> QAbstractScrollArea | None:
        widget = self.parentWidget()
        while widget is not None:
            if isinstance(widget, QAbstractScrollArea):
                return widget
            widget = widget.parentWidget()
        return None

    def _height_cap(self) -> int:
        """当前宽度/缩放下的逻辑高度上限（物理纹理 + 单帧面积）"""
        try:
            from ...card_viewers import CodeWebViewer

            try:
                dpr = float(self.devicePixelRatioF()) or 1.0
            except Exception:  # noqa: BLE001
                dpr = 1.0
            return CodeWebViewer.surface_height_limit(max(1, self.width()), dpr)
        except Exception:  # noqa: BLE001 - 取不到上限时给个保守值
            return 12000

    def set_viewport_scroll(self, enabled: bool) -> None:
        """需要吸顶操作栏的表单超过一屏就启用页内滚动，短表单仍贴合内容。"""
        if self._viewport_scroll != enabled:
            self._viewport_scroll = enabled
            self._apply_height()

    def _apply_height(self) -> None:
        if self._content_height <= 0 or self._applying_height:
            return
        if self._content_width and self._content_width != self.width():
            # 宽度变了：这份高度是按旧宽度量的。撑出去只会留一截空白，
            # 还逼 Servo 合成一张与内容不符的大表面（实测桥回执 53ms -> 1170ms）。
            self._request_height()
            return
        from PyQt5 import sip

        cap = self._height_cap()
        # 测量可能触发延迟导入和旧设置卡回收，入口时存活不代表此时仍存活。
        if sip.isdeleted(self):
            return
        viewport = 0
        if self._content_height > cap or self._viewport_scroll:
            area = self._outer_area()
            if area is not None:
                # 扣掉网页区块在页内的顶部偏移（页标题/边距）：让区块正好填满
                # 剩余视口，外层不必再为它多出一段滚动条
                container = area.widget()
                top = self.mapTo(container, QPoint(0, 0)).y() if container is not None else 0
                viewport = max(320, area.viewport().height() - max(0, top))
            else:
                viewport = 640
            if self._viewport_scroll:
                cap = min(cap, max(320, viewport - 4))
        target, inner = _committed_height_for(self._content_height, cap, viewport)
        if self._waiting_for_content:
            # 不要把首个 20px 的空容器测量压扁为一条无法显示骨架的空白。
            target = min(cap, max(target, 320))
        self._inner_scroll = inner
        if self._wheel_forwarder is not None:
            self._wheel_forwarder.enabled = not inner
        if target == self._committed_height and self.height() == target:
            return
        self._applying_height = True
        try:
            self._committed_height = target
            if not inner:
                self._last_inner_h = float(target)
            self.setFixedHeight(target)
        finally:
            self._applying_height = False
        if sip.isdeleted(self):
            return
        QTimer.singleShot(0, self._sync_render_visibility)
        self._schedule_menu_space()
        if self._scroll_restore is not None:
            # 高度已恢复：把外层滚动条拉回切走时的位置
            area = self._outer_area()
            if area is not None:
                area.verticalScrollBar().setValue(self._scroll_restore)
            self._scroll_restore = None

    def _request_height(self) -> None:
        """宽度变了：主动向页面索取新高度（JS 侧绕过 lastHeight 去重）

        页面重排到新宽度不止一帧，首次问可能还拿到旧布局；150ms 后补一次。
        """
        if self._width_sync_pending:
            return
        self._width_sync_pending = True
        self._run_js("window.__reportHeightNow && window.__reportHeightNow()")
        QTimer.singleShot(150, self._finish_width_sync)

    def _finish_width_sync(self) -> None:
        self._width_sync_pending = False
        # 首次回执可能仍是重排前的高度，但 Python 已用新宽度记账，稳定后再量一次。
        if self._view is not None:
            self._run_js("window.__reportHeightNow && window.__reportHeightNow()")

    def _schedule_menu_space(self, *_args) -> None:
        timer = self.__dict__.get("_menu_space_timer")
        if timer is not None:
            timer.start()

    def compute_menu_space(self, inner_height: float) -> dict:
        """QScrollArea 真实可见上下边界在 ``getBoundingClientRect`` 坐标系中的 y。

        SettingsWebPage 把 ServoView 撑成整页内容高度，窗口内 ``window.innerHeight``
        是整个网页高度而非屏幕一屏高度（比如网页 2600px、窗口视口仅 800px），
        因此 JS 不能用 innerHeight 判断下拉朝向。这里用 Qt 外层滚动区的视口
        屏幕 y 坐标，按 ``inner_height / view.height()`` 换算为 CSS px。
        """
        view = self._view
        ih = float(inner_height or 0.0)
        if ih <= 1:
            ih = float(self._last_inner_h or 0.0)
        if view is None or self._suspended or view.height() <= 1 or ih <= 1:
            return {}
        area = self._outer_area()
        if area is None or not area.isVisible() or not self.isVisible():
            return {"top": 0.0, "bottom": round(ih, 2)}
        vp = area.viewport()
        ratio = ih / float(view.height())
        dy = vp.mapToGlobal(QPoint(0, 0)).y() - view.mapToGlobal(QPoint(0, 0)).y()
        raw_top = dy * ratio
        raw_bottom = raw_top + vp.height() * ratio
        top = max(0.0, raw_top)
        bottom = min(ih, raw_bottom)
        return {"top": round(top, 2), "bottom": round(max(top, bottom), 2)}

    def push_menu_space(self) -> None:
        if self._view is None or self._suspended or not self.isVisible():
            return
        payload = self.compute_menu_space(0.0)
        if payload:
            self._run_js(
                "window.__setMenuSpace && window.__setMenuSpace("
                + json.dumps(payload)
                + ")"
            )

    def _hook_viewport(self) -> None:
        """盯住外层滚动区视口高度：内滚模式下区块要跟着视口变高"""
        area = self._outer_area()
        if area is None:
            return
        viewport = area.viewport()
        if viewport is self._hooked_viewport:
            self._apply_height()
            return
        if self._hooked_viewport is not None:
            try:
                self._hooked_viewport.removeEventFilter(self)
            except Exception:  # noqa: BLE001
                pass
        self._hooked_viewport = viewport
        viewport.installEventFilter(self)
        self._apply_height()
        self._schedule_menu_space()

    def showEvent(self, event):  # noqa: N802 - Qt 回调
        super().showEvent(event)
        self._watch_scroll_area()
        self._resume_view()
        self._hook_viewport()

    def hideEvent(self, event):  # noqa: N802 - Qt 回调
        super().hideEvent(event)
        self._search_target = ""
        self._sync_render_visibility()
        if self._load_stalled and not self._waiting_for_renderer:
            self._suspend_view()
        elif not self._suspended:
            # 共享宿主首次启动较慢时也保留原来的短暂复用期，避免快速切回从头启动。
            self._suspend_timer.start()

    def resizeEvent(self, event):  # noqa: N802 - Qt 回调
        super().resizeEvent(event)
        self._apply_height()

    def eventFilter(self, obj, event):  # noqa: N802 - Qt 回调
        if obj is self._hooked_viewport and event.type() == QEvent.Resize:
            self._apply_height()
            self._sync_render_visibility()
            timer = self.__dict__.get("_menu_space_timer")
            if timer is not None:
                timer.start(0)
        elif obj is self._hooked_viewport and event.type() in (QEvent.Show, QEvent.Hide):
            self._sync_render_visibility()
        return super().eventFilter(obj, event)
