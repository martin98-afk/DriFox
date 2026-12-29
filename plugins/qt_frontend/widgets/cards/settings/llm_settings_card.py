# -*- coding: utf-8 -*-
"""
大模型设置卡片 - 垂直列表布局，高度不够滚动
现已迁移到 SystemCardFrame 基类，获得统一头部布局和固定边框
"""

import json
import sys

from loguru import logger
from PyQt5.QtCore import (
    QEvent,
    QObject,
    QPoint,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    pyqtSignal,
    pyqtSlot,
)
from PyQt5.QtGui import QBrush, QColor, QFont, QIcon, QPainter, QPen
from PyQt5.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QScrollArea,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from ....qt.cards import ExpandSettingCard, OptionsSettingCard, SettingCard, SwitchSettingCard
from ....qt.controls import SearchLineEdit
from ....utils.app_icon import AppIcon

from ....dependencies import base_settings
from ....utils.design_tokens import (
    FONT_SIZE_OPTIONS,
    _DEFAULT_FONT_SIZE_KEY,
    _get_global_font,
    _LEGACY_FONT_SIZE_KEYS,
    Animations,
    Colors,
    apply_font_size_to_widget,
    font_size_css,
    get_ui_font_size,
    invalidate_font_cache,
    make_scroll_content_opaque,
    qcolor_from_token,
    scale_icon_size,
)
from ....utils.motion import HoverMotion, retarget
from ....dependencies import startup_manager
from ....utils.theme_mode import apply_light
from ....utils.scroll_tuning import install_fast_wheel
from ....utils.appearance import get_font_family_css, get_icon, invalidate_font_family_css_cache
from .list_setting_card import (
    build_skill_groups,
    discover_skills,
    estimate_enabled_skills_tokens,
)
from .system_card_frame import SystemCardFrame


class _SettingsNavButton(QToolButton):
    """选中标记在按钮内部展开，页面切换无需等待动画或重新排版。"""

    _hover: HoverMotion | None = None

    def __init__(self, parent):
        super().__init__(parent)
        self._progress = 0.0
        self.search_target = False
        self._hint_motion = None
        self._motion = None

    def enterEvent(self, a0):
        if self._hover is None and self.isEnabled():
            self._hover = HoverMotion(self)
            self._hover.set_hovered(True)
        super().enterEvent(a0)

    def set_active(self, active):
        font = self.font()
        if font.bold() != active:
            font.setBold(active)
            self.setFont(font)
        target = float(active)
        if self.isVisible() and Animations.motion_enabled():
            if self._motion is None:
                self._motion = QVariantAnimation(self)
                self._motion.valueChanged.connect(self._set_progress)
            if retarget(
                self._motion,
                self._progress,
                target,
                duration=Animations.HOVER_MS if active else Animations.PRESS_MS,
                curve=Animations.EASE_HOVER,
                epsilon=1 / 255,
            ):
                return
        elif self._motion is not None:
            self._motion.stop()
        self._set_progress(target)

    def _set_progress(self, progress):
        self._progress = progress
        self.update()

    def set_search_target(self, selected: bool) -> None:
        if self.search_target == selected:
            return
        self.search_target = selected
        if self._hint_motion is not None:
            self._hint_motion.stop()
        # 只在行尾有空位时画回车提示，长标题不缩短。失焦立即清除旧候选。
        if selected and self.isVisible() and self._hint_fits() and Animations.motion_enabled():
            if self._hint_motion is None:
                self._hint_motion = QVariantAnimation(self)
                self._hint_motion.valueChanged.connect(self._update_hint)
            retarget(
                self._hint_motion, 0.0, 1.0, duration=Animations.HOVER_MS, curve=Animations.EASE_HOVER, epsilon=0.01
            )
        self.update()

    def _hint_fits(self) -> bool:
        return self.width() >= self.sizeHint().width() + 28

    def _update_hint(self, _value):
        self.update(self.width() - 34, 0, 34, self.height())

    def _paint_enter_hint(self, painter, accent):
        # 旧窗口的列表模块可能还没有回车图标，不应阻止设置页导入和点击。
        from ... import choice_list

        draw_return_hint = getattr(choice_list, "draw_return_hint", None)
        if draw_return_hint is None:
            return
        motion = self._hint_motion
        level = motion.currentValue() if motion is not None and motion.state() == motion.Running else 1.0
        draw_return_hint(painter, self.width() - 30, (self.height() - 16) / 2, accent, level)

    def hideEvent(self, a0):
        if self._hint_motion is not None:
            self._hint_motion.stop()
        if self._motion is not None:
            self._motion.stop()
        self._progress = float(self.property("active") == "true")
        super().hideEvent(a0)

    def paintEvent(self, a0):
        # 文字和图标仍由 Qt 排版。动画只画背景与指示条，逐帧保持几何不变。
        level = self._progress
        hover = self._hover.progress if self._hover is not None else 0
        if self.isDown() or level or hover or self.search_target:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            rect = QRectF(self.rect())
            if self.isDown():
                painter.setBrush(qcolor_from_token(Colors.TAB_ACTIVE_BG))
                painter.drawRoundedRect(rect, 9, 9)
            else:
                if self.search_target and level < 1:
                    painter.setOpacity(0.08 * (1 - level))
                    painter.setBrush(qcolor_from_token(Colors.TEXT_ACCENT))
                    painter.drawRoundedRect(rect, 9, 9)
                elif hover and level < 1:
                    painter.setOpacity(hover * (1 - level))
                    painter.setBrush(qcolor_from_token(Colors.TAB_HOVER_BG))
                    painter.drawRoundedRect(rect, 9, 9)
                if level:
                    painter.setOpacity(level)
                    painter.setBrush(qcolor_from_token(Colors.SELECTED_BG))
                    painter.drawRoundedRect(rect, 9, 9)
            painter.end()
        super().paintEvent(a0)
        if not (level or self.search_target or self.hasFocus()):
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        accent = qcolor_from_token(Colors.TEXT_ACCENT)
        if self.search_target and self._hint_fits():
            self._paint_enter_hint(painter, accent)
        if self.hasFocus() or (self.search_target and not self._hint_fits()):
            painter.setPen(QPen(accent, 1))
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 9, 9)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(accent)
        painter.setOpacity(level)
        height = 8 + 8 * level
        painter.drawRoundedRect(QRectF(3, (self.height() - height) / 2, 3, height), 1.5, 1.5)
        painter.end()


class _ContentHeightLock(QObject):
    """把设置卡内容高度钉在滚动区视口：整页不再上下滚。

    插件页是主从布局，滚动由左列表与右详情各自承担；设置卡自己的
    scroll_area 若还能滚，滚轮到边界就会把两栏一起推走（看着像共用
    一个 scroll）。插件页激活时锁高，离开时解锁，其他页行为不变。
    """

    def __init__(self, area, parent=None) -> None:
        super().__init__(parent)
        self._area = area
        self._locked = False

    def enable(self) -> None:
        if self._locked:
            self._apply()
            return
        self._locked = True
        self._area.viewport().installEventFilter(self)
        self._apply()

    def disable(self) -> None:
        if not self._locked:
            return
        self._locked = False
        self._area.viewport().removeEventFilter(self)
        widget = self._area.widget()
        if widget is not None:
            widget.setMinimumHeight(0)
            widget.setMaximumHeight(16777215)

    def _apply(self) -> None:
        widget = self._area.widget()
        height = self._area.viewport().height()
        if widget is not None and height > 0:
            widget.setFixedHeight(height)

    def eventFilter(self, obj, event):  # noqa: N802 - Qt 回调
        if event.type() == QEvent.Resize:
            self._apply()
        return False


# 主题预览图缓存：{路径: (mtime, data URI)}。主题图解码 + 缩放 ~10ms/张，
# 十来个主题每次重载都重算是白费；按 mtime 失效即可。
_THEME_PREVIEW_CACHE: dict = {}


def _theme_preview_source(entry: dict) -> tuple:
    """主题条目 -> (图源路径, mtime 戳)；无图返回 ("", 0)。"""
    import os

    from .theme_style_card import _resolve_theme_image_source

    source = _resolve_theme_image_source(entry)
    if not source:
        return "", 0.0
    try:
        stamp = os.path.getmtime(source)
    except OSError:
        stamp = 0.0  # qrc 资源没有 mtime，固定键即可
    return source, stamp


def _decode_theme_preview(source: str) -> str:
    """工作线程只用 QImage 和局部缓冲区，不访问主题管理器、缓存或控件。"""
    import base64

    from PyQt5.QtCore import QBuffer, QIODevice, Qt
    from PyQt5.QtGui import QImage

    image = QImage(source)
    if image.isNull():
        return ""
    image = image.scaled(
        320, 150, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation
    )
    buffer = QBuffer()
    buffer.open(QIODevice.WriteOnly)
    # 透明插图保留透明度，避免 JPEG 黑底盖住各自的主题色。
    fmt = "PNG" if image.hasAlphaChannel() else "JPEG"
    if not image.save(buffer, fmt, -1 if fmt == "PNG" else 82):
        return ""
    return f"data:image/{fmt.lower()};base64," + base64.b64encode(bytes(buffer.data())).decode("ascii")


class _ThemePreviews(QObject):
    """每个外观页只在可见时派发一张图。切换模式时用新列表替换待办，旧结果按图源匹配。"""

    decoded = pyqtSignal(object, str)

    def __init__(self, page):
        super().__init__(page)
        self._page = page
        self._pending = {}
        self._busy = False
        self.decoded.connect(self._receive, Qt.QueuedConnection)
        page.installEventFilter(self)

    def replace(self, pending):
        self._pending = pending
        self._start_next()

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Show:
            self._start_next()
        return False

    def _start_next(self):
        if self._busy or not self._pending or not self._page.isVisible():
            return
        import weakref

        from PyQt5.QtCore import QThreadPool

        key = next(iter(self._pending))
        owner = weakref.ref(self)
        self._busy = True

        def decode():
            try:
                uri = _decode_theme_preview(key[0])
            except Exception:
                logger.exception("主题预览解码失败")
                uri = ""
            queue = owner()
            if queue is not None:
                try:
                    queue.decoded.emit(key, uri)
                except RuntimeError:
                    pass  # 页面已销毁

        QThreadPool.globalInstance().start(decode)

    def _receive(self, key, uri):
        self._busy = False
        values = self._pending.pop(key, ())
        if uri and values:
            source, stamp = key
            _THEME_PREVIEW_CACHE[source] = (stamp, uri)
            for value in values:
                self._page.set_swatch_image("theme_style", value, uri)
        self._start_next()


class _HookListBridge(QObject):
    """能力管理页的 Hooks 逻辑层（原 HookListSettingCard 接口兼容垫片）

    Hooks 列表已迁 Servo 网页，能力管理页把本桥挂在 ``hookListCard`` 属性上；
    全局卡控制器按原接口调用（_hook_manager / _hooks_config_file / _refresh /
    _add_hook / update_toggle_state）并连接四条信号，本桥把这些调用转给网页区块。
    """

    showAddHookCard = pyqtSignal()
    showEditHookCard = pyqtSignal(str, dict)
    hooksChanged = pyqtSignal()
    hookToggled = pyqtSignal(str, bool)

    def __init__(self, card, hook_manager) -> None:
        super().__init__(card)
        self._card = card
        self._hook_manager = hook_manager
        self._hooks_config_file = self._resolve_global_hooks_file()

    @staticmethod
    def _resolve_global_hooks_file():
        from pathlib import Path

        try:
            from ....dependencies import plugin_catalog

            pm = plugin_catalog
            if pm.is_initialized():
                return pm.get_global_hooks_file()
        except Exception:  # noqa: BLE001 - 插件系统未就绪时退回默认路径
            pass
        from ....dependencies import base_paths

        return Path(base_paths.get_app_data_dir()) / "plugins" / "user-custom" / "hooks" / "hooks.json"

    def _refresh(self, reload: bool = True) -> None:
        """刷新网页列表（reload 参数保留旧签名，schema 始终现读 HookManager）

        已渲染页面增量推列表，不整页 setHtml 重建（整页闪一下）；未就绪才重建。
        """
        section = self._card.__dict__.get("hooksWebSection")
        if section is None:
            return
        schema = self._card._hooks_schema()
        rows = (schema.get("sections") or [{}])[0].get("rows") or []
        row = rows[0] if rows else {}
        if row.get("key") and section.push_row(row, "__setHookList"):
            return
        section.set_schema(schema)

    def update_toggle_state(self, hook_id: str, enabled: bool) -> None:
        """跨窗口同步单项开关：只回推值，不重建整页"""
        section = self._card.__dict__.get("hooksWebSection")
        if section is not None:
            section.push_values({f"hook:{hook_id}": bool(enabled)})

    def _add_hook(self, **kwargs) -> None:
        self._card._hook_add(**kwargs)


class _McpListBridge(QObject):
    """能力管理页的 MCP 逻辑层（原 MCPListSettingCard 接口兼容垫片）

    保留原列表卡对外接口（_get_servers/_refresh/
    refresh_connections/consume_hot_reload/_get_pm/_refresh_if_visible），
    能力管理页把本桥挂在 ``mcpListCard`` 属性上、全局卡控制器照旧调用；视图
    操作改为网页增量更新（call_js），编辑仍走 MCPEditCard（showAddCard/showEditCard 信号）。
    """

    showAddCard = pyqtSignal()
    showEditCard = pyqtSignal(str, dict)

    # 后台线程 → 主线程桥接
    _hotConnectResult = pyqtSignal(str, bool, str)
    _tokenCountReady = pyqtSignal(str, dict)
    _authorizeDone = pyqtSignal(str, bool, str, bool)
    _unbindDone = pyqtSignal(str, bool, str)

    # token 估算常驻 worker（跨实例复用，卡片重建不重建线程）
    _token_worker_thread = None
    _token_calc_queue = None

    def __init__(self, card) -> None:
        super().__init__(card)
        self._card = card
        self.cfg = base_settings()
        self._token_calc_running = False
        # 防抖：同一 server 只保留最后一次目标状态
        self._switch_debounce_timer = QTimer(self)
        self._switch_debounce_timer.setSingleShot(True)
        self._switch_debounce_timer.setInterval(300)
        self._switch_debounce_timer.timeout.connect(self._do_debounced_switch)
        self._switch_debounce_timer.timeout.connect(self._do_debounced_global_switch)
        self._pending_server_switches = {}
        self._pending_global_switch = True
        self._global_switch_pending = False
        # 自触发抑制：本页开关操作不触发 watchfiles 热重载回刷（过期时间戳，自动失效）
        self._suppress_hot_reload_until = 0.0
        self._hot_reload_dirty = False
        # 状态轮询：只在 MCP 页可见时跑
        self._status_timer = QTimer(self)
        self._status_timer.setInterval(3000)
        self._status_timer.timeout.connect(self._refresh_status_dots)
        self._status_timer.timeout.connect(self._update_mcp_token_count)

        self._hotConnectResult.connect(self._on_hot_connect_result)
        self._tokenCountReady.connect(self.setCount)
        self._recoveries = {}
        self._authorizeDone.connect(self._on_authorize_done)
        self._unbindDone.connect(self._on_unbind_done)
        QTimer.singleShot(500, self._refresh_status_dots)

    # ── 数据源 ──────────────────────────────────────

    def _section(self):
        return self._card.__dict__.get("mcpWebSection")

    def _get_pm(self):
        from ....dependencies import mcp_sources

        return mcp_sources

    def _get_servers(self) -> list:
        pm = self._get_pm()
        if pm.is_initialized():
            return pm.get_mcp_servers()
        return []

    def _get_mcp_manager(self):
        from ....dependencies import mcp_clients

        return mcp_clients()

    def _credential_plugin(self, name: str) -> str:
        from pathlib import Path

        server = next((s for s in self._get_servers() if s.get("name") == name), None)
        source = str((server or {}).get("_source", ""))
        if source and source.endswith(".json"):
            return Path(source).parent.name
        return ""

    # ── 刷新 ────────────────────────────────────────

    def _refresh(self) -> None:
        """列表内容变化（增删改/热重载）：已渲染页面增量推列表，未就绪才重建"""
        section = self._section()
        if section is not None:
            schema = self._card._mcp_schema()
            rows = (schema.get("sections") or [{}])[0].get("rows") or []
            row = rows[0] if rows else {}
            if not (row.get("key") and section.push_row(row, "__setMcpList")):
                section.set_schema(schema)
        self._refresh_status_dots()
        self._update_mcp_token_count()

    @staticmethod
    def _state_badge(state: str) -> tuple:
        from ....dependencies import mcp

        if state == mcp.MCPState.CONNECTED:
            return "已连接", "ok"
        if state == mcp.MCPState.CONNECTING:
            return "连接中", "warn"
        if state == mcp.MCPState.FAILED:
            return "连接失败", "danger"
        if state == mcp.MCPState.AUTH_EXPIRED:
            return "授权失效", "danger"
        return "已关闭", "off"

    @staticmethod
    def _connection_mode(server: dict) -> str:
        if server.get("enabled", True):
            return "always"
        return "auto" if server.get("onDemand") is True else "off"

    @staticmethod
    def _connection_badge(server: dict, status: dict, global_on: bool) -> tuple:
        if not global_on:
            return "总开关已关", "off"
        mode = _McpListBridge._connection_mode(server)
        state = status.get("state")
        if state == "auth_expired":
            return "授权失效", "danger"
        if mode == "off":
            return "已关闭", "off"
        if mode == "auto" and status.get("ephemeral") and status.get("connected"):
            return "临时连接中", "ok"
        if state in ("disabled", None):
            return ("待调用", "off") if mode == "auto" else ("未连接", "warn")
        return _McpListBridge._state_badge(state)

    def _refresh_status_dots(self) -> None:
        """3s 轮询：批量回推每台服务器的连接状态（不重建列表）"""
        from ....utils.window_drag_state import any_window_dragging

        if any_window_dragging:
            return
        section = self._section()
        if section is None:
            return
        try:
            mgr = self._get_mcp_manager()
            if not mgr:
                return
            status_map = {s["name"]: s for s in mgr.get_status()}
            global_on = self.cfg.mcp_enabled.value
            items = []
            tools = []
            for server in self._get_servers():
                name = server.get("name", "")
                st = status_map.get(name, {})
                tools.append([name, st.get("tools", []) if global_on and st.get("connected") else []])
                text, tone = self._connection_badge(server, st, global_on)
                items.append([name, text, tone])
            if items:
                section.call_js("__setMcpStates", items)
                if tools != self.__dict__.get("_last_tool_names"):
                    self._last_tool_names = tools
                    section.call_js("__setCapabilityTools", tools)
        except Exception:
            logger.debug("[MCP] 刷新状态徽章异常（卡片初始化时暂无可读状态）")

    def setCount(self, text: str, per_server: dict = None) -> None:
        """摘要（服务器计数 + token）+ 行内 token 占用"""
        section = self._section()
        if section is None:
            return
        section.call_js("__setMcpSummary", text)
        counts = {}
        for name, count in (per_server or {}).items():
            counts[name] = f"~{count:,} tokens" if count else ""
        if counts:
            section.call_js("__setMcpTokensMap", counts)

    def _set_auth_state(self, name: str, kind: str) -> None:
        """授权按钮四态：authorize / authorizing / authorized / busy"""
        section = self._section()
        if section is None:
            return
        if kind == "authorizing":
            section.call_js("__setMcpAuth", name, "中止", f"mcp:cancel:{name}", True)
        elif kind == "authorized":
            section.call_js("__setMcpAuth", name, "解绑", f"mcp:unbind:{name}", True)
        elif kind == "busy":
            section.call_js("__setMcpAuth", name, "处理中", "", False)
        else:
            section.call_js("__setMcpAuth", name, "授权", f"mcp:authorize:{name}", False)

    # ── 热连接 ──────────────────────────────────────

    def _hot_connect(self, name: str, config: dict, force: bool = False) -> None:
        mgr = self._get_mcp_manager()
        if not self.cfg.mcp_enabled.value:
            return
        if not force:
            already = any(st["name"] == name and st["connected"] for st in mgr.get_status())
            if already:
                return

        def on_done(n, success, error_msg=""):
            self._hotConnectResult.emit(n, success, error_msg)

        mgr.connect_server_background(name, config, on_done=on_done)

    def _hot_disconnect(self, name: str) -> None:
        self._get_mcp_manager().disconnect_server_background(name)

    def _hot_disconnect_all(self) -> None:
        self._get_mcp_manager().disconnect_all_background()

    def _on_hot_connect_result(self, name: str, success: bool, error_msg: str = "") -> None:
        self._refresh_status_dots()
        if success:
            logger.info(f"[MCP] '{name}' 热连接成功")
            return
        from ...tab_manager_window import TabManagerWindow
        from ....qt.info_bar import InfoBar, InfoBarPosition

        parent = TabManagerWindow.get_instance() or self._card.window()
        hint = error_msg or "未知错误"
        if hint == "服务器正在操作中，请稍后重试":
            return
        logger.warning(f"[MCP] '{name}' 热连接失败: {hint}")
        InfoBar.error(
            title=f"MCP 连接失败: {name}",
            content=hint,
            parent=parent,
            duration=6000,
            position=InfoBarPosition.BOTTOM,
        )

    # ── 授权 / 解绑 ─────────────────────────────────

    def start_recovery(self, name, recovery):
        """用户点击后才打开外部授权页面，再次核对服务和接管开关。"""
        config = next((s for s in self._get_servers() if s.get("name") == name), None)
        if not recovery.valid(config):
            return
        self._recoveries[name] = recovery
        if recovery.action == "oauth":
            self._on_authorize_server(name)
        elif recovery.action == "key":
            self._open_get_url(name)

    def _resume_recovery(self, name, config):
        import threading

        recovery = self._recoveries.pop(name, None)
        if not recovery:
            return False
        if not recovery.valid(config):
            return True
        manager = self._get_mcp_manager()
        self._clear_probe(name)

        def reconnect():
            try:
                ok, message = manager.enable_ephemeral(name, recovery=recovery)
            except Exception:
                ok, message = False, "自动重连失败，请检查服务状态。"
            try:
                self._hotConnectResult.emit(name, ok, "" if ok else str(message))
            except RuntimeError:
                pass  # 用户已关闭页面

        threading.Thread(target=reconnect, name="mcp-recovery", daemon=True).start()
        return True

    def _on_authorize_server(self, name: str) -> None:
        from pathlib import Path

        from ....qt.info_bar import InfoBar, InfoBarPosition

        server_cfg = next((s for s in self._get_servers() if s.get("name", "") == name), None)
        if not server_cfg:
            return
        auth = server_cfg.get("auth") or {}
        if auth.get("type") != "oauth":
            return
        src = str(server_cfg.get("_source", ""))
        plugin = Path(src).parent.name if src.endswith(".json") else ""
        if not plugin:
            InfoBar.warning(
                "无法授权",
                "该服务器不在插件目录内，无法确定 token 存储位置。",
                parent=self._card.window(),
                duration=4000,
                position=InfoBarPosition.BOTTOM,
            )
            return

        self._set_auth_state(name, "authorizing")

        def _work():
            from ....dependencies import oauth

            _cancelled = False
            try:
                session = oauth().authorize(
                    plugin, name, server_cfg.get("url", ""), auth
                )
                ok = session.status == "done"
                msg = session.error or ""
                _cancelled = session.status == "cancelled"
            except Exception as e:  # noqa: BLE001 - 授权链路兜底
                ok, msg = False, str(e)
            self._authorizeDone.emit(name, ok, msg, _cancelled)

        import threading

        threading.Thread(target=_work, name=f"mcp-oauth-{name}", daemon=True).start()

    def _on_cancel_authorize(self, name: str) -> None:
        from pathlib import Path

        server_cfg = next((s for s in self._get_servers() if s.get("name", "") == name), None)
        src = str((server_cfg or {}).get("_source", ""))
        plugin = Path(src).parent.name if src.endswith(".json") else ""
        if not plugin:
            return
        from ....dependencies import oauth

        try:
            oauth().cancel(plugin, name)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[MCP] 中止授权失败 {name}: {e}")

    def _on_authorize_done(self, name: str, ok: bool, error: str, cancelled: bool = False) -> None:
        from ....qt.info_bar import InfoBar, InfoBarPosition

        if ok:
            self._clear_probe(name)
        else:
            self._recoveries.pop(name, None)
        self._set_auth_state(name, "authorized" if ok else "authorize")
        parent = self._card.window()
        if ok:
            cfg = next((s for s in self._get_servers() if s.get("name", "") == name), None)
            recovering = self._resume_recovery(name, cfg)
            connect = not recovering and cfg and cfg.get("enabled", True) and self.cfg.mcp_enabled.value
            InfoBar.success(
                "授权成功",
                f"「{name}」已授权" + ("，正在连接…" if connect else ""),
                parent=parent,
                duration=3000,
                position=InfoBarPosition.BOTTOM,
            )
            if connect:
                self._hot_connect(name, cfg, force=True)
        elif cancelled:
            InfoBar.info(
                "已中止授权",
                f"「{name}」的授权已中止，可随时重新发起。",
                parent=parent,
                duration=3000,
                position=InfoBarPosition.BOTTOM,
            )
        else:
            InfoBar.error(
                "授权失败",
                error or "授权未完成，请重试。",
                parent=parent,
                duration=5000,
                position=InfoBarPosition.BOTTOM,
            )

    def _on_unbind_server(self, name: str) -> None:
        from pathlib import Path

        from ....qt.info_bar import InfoBar, InfoBarPosition

        from ...common_dialogs import ConfirmDialog

        confirmed = [False]
        dialog = ConfirmDialog(
            title="解绑授权",
            content=f"确定要解除「{name}」的 OAuth 授权吗？\n将断开连接并清除本地保存的凭证，下次连接需重新授权。",
            confirm_text="解绑",
            cancel_text="取消",
            parent=self._card.window(),
        )
        dialog.confirmed.connect(lambda: confirmed.__setitem__(0, True))
        dialog.exec_()
        if not confirmed[0]:
            return

        server_cfg = next((s for s in self._get_servers() if s.get("name", "") == name), None)
        if not server_cfg:
            return
        src = str(server_cfg.get("_source", ""))
        plugin = Path(src).parent.name if src.endswith(".json") else ""
        if not plugin:
            InfoBar.warning(
                "无法解绑",
                "该服务器不在插件目录内，无法定位已保存的凭证。",
                parent=self._card.window(),
                duration=4000,
                position=InfoBarPosition.BOTTOM,
            )
            return

        self._hot_disconnect(name)
        self._set_auth_state(name, "busy")

        def _work():
            from ....dependencies import oauth

            try:
                ok = oauth().revoke(plugin, name)
                msg = "" if ok else "凭证清除失败，请查看日志"
            except Exception as e:  # noqa: BLE001
                ok, msg = False, str(e)
            self._unbindDone.emit(name, ok, msg)

        import threading

        threading.Thread(target=_work, name=f"mcp-oauth-unbind-{name}", daemon=True).start()

    def _on_unbind_done(self, name: str, ok: bool, error: str) -> None:
        from ....qt.info_bar import InfoBar, InfoBarPosition

        if ok:
            self._clear_probe(name)
        self._set_auth_state(name, "authorize")
        parent = self._card.window()
        if ok:
            InfoBar.success(
                "已解绑",
                f"「{name}」的授权凭证已清除，下次连接需重新授权。",
                parent=parent,
                duration=3000,
                position=InfoBarPosition.BOTTOM,
            )
        else:
            InfoBar.error(
                "解绑失败",
                error or "凭证清除失败，请查看日志。",
                parent=parent,
                duration=5000,
                position=InfoBarPosition.BOTTOM,
            )

    # ── 凭证 ────────────────────────────────────────

    def _write_credential(self, name: str, value: str) -> None:
        from ....dependencies import mcp

        plugin = self._credential_plugin(name)
        if not plugin:
            return
        if mcp.set_credential(plugin, name, value.strip()):
            self._on_credential_saved(name)
        else:
            from ....qt.info_bar import InfoBar

            InfoBar.error(
                title="保存失败",
                content="写入插件配置时出错，详见日志",
                parent=self._card.window(),
            )

    def _on_credential_saved(self, name: str) -> None:
        """Key 保存后重连该服务器（先断开，下一轮事件循环再连）"""
        servers = {s.get("name"): s for s in self._get_servers()}
        config = servers.get(name)
        if self._resume_recovery(name, config):
            return
        if config is None or not config.get("enabled", True) or not self.cfg.mcp_enabled.value:
            return
        self._hot_disconnect(name)
        QTimer.singleShot(0, lambda: self._hot_connect(name, config, force=True))

    def _open_get_url(self, name: str) -> None:
        import webbrowser

        from ....dependencies import mcp_recovery

        server = next((s for s in self._get_servers() if s.get("name") == name), None)
        url = mcp_recovery.key_page(server or {})
        if not url:
            return
        try:
            webbrowser.open(url)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[MCP] 打开申请页失败：{type(e).__name__}")

    # ── 开关（防抖）─────────────────────────────────

    def _on_global_switch(self, enabled: bool) -> None:
        self._pending_global_switch = enabled
        self._global_switch_pending = True
        self._switch_debounce_timer.start()

    def _do_debounced_global_switch(self) -> None:
        if not self._global_switch_pending:
            return
        self._global_switch_pending = False
        enabled = self._pending_global_switch
        import time

        self._suppress_hot_reload_until = time.time() + 3.0
        self.cfg.set(self.cfg.mcp_enabled, enabled, save=True)
        if enabled:
            for s in self._get_servers():
                if s.get("enabled", True):
                    self._hot_connect(s.get("name", ""), s)
        else:
            self._hot_disconnect_all()
        self._refresh_status_dots()
        self._update_mcp_token_count()

    def _on_enabled_changed(self, name: str, enabled: bool) -> None:
        self._pending_server_switches[name] = enabled
        self._switch_debounce_timer.start()

    def _on_mode_changed(self, name: str, mode: str) -> None:
        if mode in ("always", "auto", "off"):
            self._pending_server_switches[name] = mode
            self._switch_debounce_timer.start()

    def _do_debounced_switch(self) -> None:
        if not self._pending_server_switches:
            return
        tasks = dict(self._pending_server_switches)
        self._pending_server_switches.clear()
        import time

        self._suppress_hot_reload_until = time.time() + 3.0
        servers = self._get_servers()
        pm = self._get_pm()
        for name, mode in tasks.items():
            previous = next((s for s in servers if s.get("name") == name), None)
            if not previous:
                continue
            # 兼容旧布尔开关。只写连接偏好，不回写已展开的命令、环境变量或凭据。
            enabled = mode is True or mode == "always"
            fields = {"enabled": enabled, "onDemand": mode == "auto"}
            if pm.update_mcp_server(name, {"_source": previous.get("_source", ""), **fields}) is False:
                from ....qt.info_bar import InfoBar

                self._refresh_if_visible()
                InfoBar.error(
                    title="连接方式未保存", content=f"请检查「{name}」配置文件的写入权限。",
                    parent=self._card.window(), duration=4000,
                )
                continue
            if enabled and self.cfg.mcp_enabled.value:
                self._hot_connect(name, {**previous, **fields}, force=True)
            else:
                self._hot_disconnect(name)
        self._refresh_status_dots()
        self._update_mcp_token_count()

    # ── 增删改 ──────────────────────────────────────

    def _on_remove_server(self, name: str) -> None:
        from ....qt.info_bar import InfoBar

        from ...common_dialogs import ConfirmDialog

        server_data = next((s for s in self._get_servers() if s.get("name") == name), None)
        if server_data and not self._is_user_added(server_data):
            InfoBar.warning(
                title="不可删除",
                content=f"「{name}」由插件提供，无法删除。停用请直接关闭开关，或禁用该插件。",
                parent=self._card.window(),
            )
            return
        confirmed = [False]
        dialog = ConfirmDialog(
            title="删除 MCP 服务器",
            content=f"确定要删除 MCP 服务器「{name}」吗？\n删除后将不再出现在列表中。",
            confirm_text="删除",
            cancel_text="取消",
            parent=self._card.window(),
        )
        dialog.confirmed.connect(lambda: confirmed.__setitem__(0, True))
        dialog.exec_()
        if confirmed[0]:
            self._hot_disconnect(name)
            self._get_pm().remove_mcp_server(name)
            self._refresh()

    @staticmethod
    def _is_user_added(data: dict) -> bool:
        from pathlib import Path

        source = data.get("_source", "")
        if not source or not str(source).endswith(".json"):
            return True
        return Path(str(source)).parent.name == "user-custom"

    def _show_edit_dialog(self, name: str) -> None:
        from ....qt.info_bar import InfoBar

        server_data = next((s for s in self._get_servers() if s.get("name") == name), None)
        if not server_data:
            return
        if not self._is_user_added(server_data):
            InfoBar.warning(
                title="不可编辑",
                content=f"「{name}」由插件提供，配置随插件更新。如需修改请编辑插件目录下的 .mcp.json。",
                parent=self._card.window(),
            )
            return
        self.showEditCard.emit(name, server_data)

    # ── 门禁 / 探活 / 补连 ──────────────────────────

    def _mcp_gate_key(self, name: str) -> str:
        from ....dependencies import mcp_lsp_safety

        config = next((s for s in self._get_servers() if s.get("name") == name), {})
        return mcp_lsp_safety.derive_gate_key("mcp", name, config)

    def _kick_probe(self) -> None:
        try:
            if not self.cfg.mcp_enabled.value:
                return
            self._get_mcp_manager().probe_servers_background()
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[MCP] 触发探活失败: {e}")

    def _clear_probe(self, name: str) -> None:
        try:
            self._get_mcp_manager().clear_probe(name)
            self._refresh_status_dots()
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[MCP] 清除探活结果失败 {name}: {e}")

    def refresh_connections(self) -> None:
        """重新连接所有已启用但未连接的服务器"""
        from ....dependencies import mcp_lsp_safety

        mgr = self._get_mcp_manager()
        servers = self._get_servers()
        if not self.cfg.mcp_enabled.value:
            return
        status_list = mgr.get_status()
        for s in servers:
            if not s.get("enabled", True):
                continue
            name = s.get("name", "")
            key = self._mcp_gate_key(name) if s.get("command") else ""
            if mcp_lsp_safety.is_pending_confirm_by_key(key) or mcp_lsp_safety.is_session_denied(key):
                continue
            already = any(st["name"] == name and st["connected"] for st in status_list)
            if not already:
                self._hot_connect(name, s, force=True)

    def _refresh_if_visible(self) -> None:
        if self._card.isVisible() and self._card.__dict__.get("_current_tab") == "mcp":
            self._refresh()
        else:
            self._hot_reload_dirty = True

    def consume_hot_reload(self) -> bool:
        import time

        now = time.time()
        if now < self._suppress_hot_reload_until:
            self._suppress_hot_reload_until = 0.0
            return True
        self._suppress_hot_reload_until = 0.0
        return False

    def _sync_status_timer(self) -> None:
        """状态轮询只在 MCP 页可见时跑"""
        visible = self._card.isVisible() and self._card.__dict__.get("_current_tab") == "mcp"
        if visible:
            self._status_timer.start()
            self._kick_probe()
            if self._hot_reload_dirty:
                self._hot_reload_dirty = False
                QTimer.singleShot(0, self._refresh)
        else:
            self._status_timer.stop()

    # ── token 估算（常驻 worker）────────────────────

    def _update_mcp_token_count(self) -> None:
        if getattr(self, "_token_calc_running", False):
            return
        self._token_calc_running = True
        import queue
        import threading

        cls = _McpListBridge
        if cls._token_worker_thread is None or not cls._token_worker_thread.is_alive():
            if cls._token_calc_queue is None:
                cls._token_calc_queue = queue.Queue(maxsize=1)
            t = threading.Thread(target=cls._token_worker_loop, name="mcp-token-calc", daemon=True)
            cls._token_worker_thread = t
            t.start()
        import weakref

        try:
            cls._token_calc_queue.put_nowait(weakref.ref(self))
        except Exception:  # noqa: BLE001 - 单飞队列满即丢弃本次
            pass

    @staticmethod
    def _token_worker_loop() -> None:
        import queue

        from PyQt5 import sip

        q = _McpListBridge._token_calc_queue
        while True:
            ref = q.get()
            bridge = ref() if ref is not None else None
            if bridge is None:
                continue
            try:
                if sip.isdeleted(bridge):
                    continue
                import json as _json

                from ....dependencies import base_tokens

                servers = bridge._get_servers()
                count = len(servers)
                enabled_count = sum(1 for s in servers if s.get("enabled", True))
                base = f"{enabled_count}/{count}"
                mgr = bridge._get_mcp_manager()
                token_count = 0
                per_server = {}
                if mgr and bridge.cfg.mcp_enabled.value:
                    for name, schemas in mgr.get_tool_schemas_by_server().items():
                        if not schemas:
                            continue
                        n = base_tokens.estimate_tokens(_json.dumps(schemas, ensure_ascii=False))
                        per_server[name] = n
                        token_count += n
                bridge._tokenCountReady.emit(f"{base} · ~{token_count:,} tokens", per_server)
            except RuntimeError:
                pass
            except Exception as e:  # noqa: BLE001
                logger.debug(f"[MCP] token 估算后台计算失败: {e}")
            finally:
                try:
                    if not sip.isdeleted(bridge):
                        bridge._token_calc_running = False
                except (RuntimeError, TypeError):
                    pass


class _ProviderListBridge(QObject):
    """供应商列表迁 Servo 后的逻辑层

    保留原 ProviderListSettingCard 对外接口（_refresh_items 与四条信号），
    main_widget 的云同步刷新与全局卡控制器的添加/编辑接线照旧可用；
    视图操作改为网页增量更新，编辑仍走服务商编辑卡。
    """

    providerChanged = pyqtSignal(dict)
    defaultProviderChanged = pyqtSignal(str)
    showAddProviderCard = pyqtSignal()
    showEditProviderCard = pyqtSignal(str, dict)
    presetPicked = pyqtSignal(str)
    _registry_ready = pyqtSignal()

    def __init__(self, card) -> None:
        super().__init__(card)
        self._card = card
        self.cfg = base_settings()
        self._is_deleting = False
        self._pending_refresh = True
        self.wall_pending = True
        self._icons_to_warm: list[str] = []
        self._icon_timer = QTimer(self)
        self._icon_timer.setInterval(16)
        self._icon_timer.timeout.connect(self._warm_icons)
        self._warming_registry = False
        self._registry_ready.connect(self._resume_icon_warmup, Qt.QueuedConnection)

    def _load_templates(self, registry) -> None:
        """与启动队列共用注册表的并发去重。后台只加载插件，不碰 Qt 图像。"""
        import weakref

        from PyQt5.QtCore import QThreadPool

        if self._warming_registry:
            return
        self._warming_registry = True
        owner = weakref.ref(self)

        def load():
            try:
                registry.ensure_loaded()
            except Exception:
                logger.exception("[ProviderPage] 供应商模板预加载失败")
            finally:
                bridge = owner()
                if bridge is not None:
                    try:
                        bridge._registry_ready.emit()
                    except RuntimeError:
                        pass  # 设置卡已被销毁

        QThreadPool.globalInstance().start(load)

    def _resume_icon_warmup(self) -> None:
        self._warming_registry = False
        if not self.wall_pending:
            return
        section = self._section()
        if section is None or not section.isVisible():
            self._pending_refresh = True
            return
        if self._card.__dict__.get("_provider_view_request") == "wall":
            self._refresh_items()
            return
        from ....dependencies import provider_catalog

        if provider_catalog.is_ready():
            self._icon_timer.start()

    def _warm_icons(self) -> None:
        """只在列表停留期间分批准备图标，Qt 图像操作留在主线程。"""
        import time

        section = self._section()
        if section is None or not section.isVisible() or not self.wall_pending:
            self._icon_timer.stop()
            self._icons_to_warm.clear()
            return
        if not self._icons_to_warm:
            from ....dependencies import provider_catalog

            registry = provider_catalog
            if not registry.is_ready():
                self._icon_timer.stop()
                self._load_templates(registry)
                return
            self._icons_to_warm = [p.name for p in registry.all()]
        deadline = time.perf_counter() + 0.002
        while self._icons_to_warm and time.perf_counter() < deadline:
            self._card._provider_icon_uri(self._icons_to_warm.pop())
        if not self._icons_to_warm:
            self._icon_timer.stop()

    def _section(self):
        return self._card.__dict__.get("providerWebSection")

    def _providers(self) -> dict:
        value = self.cfg.llm_saved_providers.value
        return dict(value) if isinstance(value, dict) else {}

    def _default_provider(self) -> str:
        return str(self.cfg.llm_selected_model.value or "")

    def _refresh_items(self) -> None:
        """列表内容变化：已渲染页面增量推列表，未就绪时重建 schema

        set_schema 会整页 setHtml 重建（删一个供应商整页闪一下），列表数据
        变化只需页面内重渲染列表；main_widget 云同步/热重载路径同用此入口。
        """
        if self._is_deleting:
            return
        section = self._section()
        if section is None:
            return
        # 设置通常打开在个人页。隐藏期间合并配置变更，避免反复解析供应商墙图标。
        if self._card.__dict__.get("_current_tab", "provider") != "provider":
            self._pending_refresh = True
            return
        include_wall = self._card.__dict__.get("_provider_view_request") == "wall"
        if include_wall and self.__dict__.get("_warming_registry", False):
            self._pending_refresh = True
            return
        schema = self._card._provider_schema(include_wall=include_wall)
        rows = (schema.get("sections") or [{}])[0].get("rows") or []
        row = rows[0] if rows else {}
        if not (row.get("key") and section.push_row(row, "__setProviderList")):
            section.set_schema(schema)
        self._pending_refresh = False
        self.wall_pending = not include_wall
        if self.wall_pending and not self._icon_timer.isActive():
            self._icon_timer.start()

    @staticmethod
    def _provider_group_key(config_id: str, info: dict) -> str:
        """供应商所属分组（与 _provider_schema 分组口径一致，用于限制组内排序）。"""
        from ....dependencies import provider_profiles
        from .provider_setting_card import _group_of

        cap = provider_profiles.resolve_capability_type(info)
        if cap != "chat":
            return f"cap:{cap}"
        return _group_of(info.get("provider_name", config_id), info)

    def _move_provider_payload(self, payload) -> None:
        """供应商列表拖拽排序：只允许同类分组内部移动，顺序写回配置字典。"""
        if not isinstance(payload, dict):
            return
        name = str(payload.get("name") or "")
        target = str(payload.get("target") or "")
        if not name or not target or name == target:
            return
        providers = self._providers()
        if name not in providers or target not in providers:
            return
        if self._provider_group_key(name, providers[name]) != self._provider_group_key(
            target, providers[target]
        ):
            return
        before = bool(payload.get("before", True))
        keys = list(providers.keys())
        try:
            keys.remove(name)
            target_idx = keys.index(target)
        except ValueError:
            return
        keys.insert(target_idx if before else target_idx + 1, name)
        new_providers = {k: providers[k] for k in keys}
        from ....qt.config import qconfig

        qconfig.set(self.cfg.llm_saved_providers, new_providers, save=True)
        self.providerChanged.emit(new_providers)
        self._refresh_items()

    def _select_provider(self, config_id: str) -> None:
        """点击行：设为默认服务商（写 llm_selected_model）"""
        providers = self._providers()
        info = providers.get(config_id)
        if info is None:
            return
        if self._default_provider() == config_id:
            return
        from ....qt.config import qconfig

        qconfig.set(self.cfg.llm_selected_model, config_id, save=True)
        section = self._section()
        if section is not None:
            section.call_js("__setProviderDefault", config_id)
        self.defaultProviderChanged.emit(config_id)

    def _show_add_dialog(self) -> None:
        self.showAddProviderCard.emit()

    def _show_edit_dialog(self, config_id: str) -> None:
        info = self._providers().get(config_id)
        if info is None:
            return
        self.showEditProviderCard.emit(config_id, info)

    def _remove_provider(self, config_id: str) -> None:
        from ...common_dialogs import ConfirmDialog

        providers = self._providers()
        info = providers.get(config_id)
        if info is None:
            return
        name = info.get("name", "") or info.get("provider_name", config_id)
        confirmed = [False]
        dialog = ConfirmDialog(
            title="删除供应商",
            content=f"确定要删除供应商「{name}」吗？\n删除后将不再出现在列表中。",
            confirm_text="删除",
            cancel_text="取消",
            parent=self._card.window(),
        )
        dialog.confirmed.connect(lambda: confirmed.__setitem__(0, True))
        dialog.exec_()
        if not confirmed[0]:
            return

        self._is_deleting = True
        try:
            from ....qt.config import qconfig

            del providers[config_id]
            qconfig.set(self.cfg.llm_saved_providers, providers, save=True)
            # 清理凭证库残留
            try:
                from ....dependencies import secret_store

                secret_store.SecretStore().delete(secret_store.provider_account(config_id))
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[ProviderList] 清理凭证库失败 config_id={config_id}: {e}")
            # 已删配置退出用量轮询
            try:
                from ....dependencies import base_usage

                base_usage().invalidate(config_id)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[ProviderList] UsageService 失效失败 config_id={config_id}: {e}")
            self.providerChanged.emit(providers)
            if self._default_provider() in (config_id, info.get("provider_name")):
                keys = list(providers.keys())
                qconfig.set(self.cfg.llm_selected_model, keys[0] if keys else "", save=True)
                self.defaultProviderChanged.emit(self.cfg.llm_selected_model.value)
        finally:
            self._is_deleting = False
            QTimer.singleShot(0, self._refresh_items)


class CapabilityActions:
    """能力管理 Web 面板与上下文设置共用的配置读写和详情接口。"""

    # ── MCP 页数据/动作（Servo 列表）─────────────────────────

    def _mcp_bridge(self):
        bridge = self.__dict__.get("mcpListCard")
        return bridge if isinstance(bridge, _McpListBridge) else None

    def _mcp_schema(self) -> dict:
        from .mcp_setting_card import (
            _MCP_TYPE_GROUPS,
            MCPServerRow,
        )

        bridge = self._mcp_bridge()
        servers = bridge._get_servers() if bridge is not None else []
        global_on = bool(self.cfg.mcp_enabled.value)
        status_map = {}
        if bridge is not None:
            try:
                status_map = {s["name"]: s for s in bridge._get_mcp_manager().get_status()}
            except Exception:  # noqa: BLE001 - 管理器未就绪时按未连接渲染
                status_map = {}

        buckets = {}
        for data in servers:
            buckets.setdefault(data.get("type") or "stdio", []).append(data)

        groups = []
        ordered = list(_MCP_TYPE_GROUPS)
        known = {key for key, _title in ordered}
        for type_key in buckets:
            if type_key not in known:
                ordered.append((type_key, f"其他 · {type_key}"))
        for type_key, title in ordered:
            group_servers = buckets.get(type_key)
            if not group_servers:
                continue
            items = [
                self._mcp_item(data, global_on, status_map, MCPServerRow)
                for data in group_servers
            ]
            groups.append({"key": type_key, "label": title, "items": items})

        summary = ""
        if bridge is not None:
            enabled_count = sum(1 for s in servers if s.get("enabled", True))
            summary = f"{enabled_count}/{len(servers)}"
        return {
            "sections": [
                {
                    # 页面标题已是「MCP」，区块不再重复一层标题
                    "title": "",
                    "desc": "管理 MCP Server 连接；开关即时生效，添加与编辑沿用原卡片",
                    "rows": [
                        {
                            "type": "mcp",
                            "key": "mcp_list",
                            "groups": groups,
                            "summary": summary,
                            "global_key": "mcp_global",
                            "global_label": "总开关",
                            "search_placeholder": "搜索服务器 / 命令 / URL",
                            "empty": "暂无 MCP 服务器，点「添加」创建",
                            "add_label": "添加",
                            "add_action": "mcp:add",
                        }
                    ],
                }
            ]
        }

    def _mcp_item(self, data: dict, global_on: bool, status_map: dict, row_cls) -> dict:
        name = data.get("name", "")
        server_type = data.get("type", "stdio")
        if server_type == "stdio":
            desc = f"{data.get('command', '')} {' '.join(data.get('args', []))}".strip()
        else:
            desc = data.get("url", "")
        enabled = bool(data.get("enabled", True))
        st = status_map.get(name) or {}
        badge, tone = _McpListBridge._connection_badge(data, st, global_on)
        tools = (st.get("tools") or []) if global_on and st.get("connected") else []

        auth_item = None
        if (data.get("auth") or {}).get("type") == "oauth":
            authorized = row_cls._has_oauth_token(data)
            auth_item = {
                "label": "解绑" if authorized else "授权",
                "action": f"mcp:unbind:{name}" if authorized else f"mcp:authorize:{name}",
                "danger": authorized,
            }

        from ....dependencies import mcp_recovery

        cred_item = None
        cred = data.get("credential")
        if isinstance(cred, dict) and cred:
            bridge = self._mcp_bridge()
            plugin = bridge._credential_plugin(name) if bridge is not None else ""
            value = ""
            if plugin:
                try:
                    from ....dependencies import mcp

                    value = mcp.get_credential(plugin, name) or ""
                except Exception:  # noqa: BLE001
                    value = ""
            cred_item = {
                "label": cred.get("label") or "Key",
                "placeholder": cred.get("placeholder") or "粘贴 Key 后自动保存",
                "value": value,
                "get_url": mcp_recovery.key_page(data),
            }

        return {
            # 前缀须与 _mcp_values / _write_mcp_value 的 ``mcp_on:`` 对齐，
            # 否则开关点击的写入会被分发器忽略（点了没反应）
            "key": f"mcp_on:{name}",
            "name": name,
            "icon": self._mcp_icon_uri(data),
            "desc": desc,
            "badge": badge,
            "tone": tone,
            "tokens": "",
            "checked": enabled,
            "editable": row_cls._is_user_added(data),
            "auth": auth_item,
            "cred": cred_item,
            "mode": _McpListBridge._connection_mode(data),
            "tools": tools,
            "search": " ".join([name, desc, server_type, *tools]),
        }

    _MCP_ICON_CACHE: dict = {}

    @classmethod
    def _mcp_icon_uri(cls, data: dict) -> str:
        """插件图标 → PNG data URI（网页 <img> 用），按名称+主题缓存"""
        from .mcp_setting_card import _resolve_mcp_server_icon

        name = data.get("name", "")
        try:
            from ....qt.config import isDarkTheme

            key = (name, bool(isDarkTheme()))
        except Exception:  # noqa: BLE001
            key = (name, False)
        if key in cls._MCP_ICON_CACHE:
            return cls._MCP_ICON_CACHE[key]
        uri = ""
        try:
            icon = _resolve_mcp_server_icon(data)
            if icon is not None:
                import base64

                from PyQt5.QtCore import QBuffer, QIODevice

                pix = icon.pixmap(26, 26)
                if not pix.isNull():
                    buf = QBuffer()
                    buf.open(QIODevice.WriteOnly)
                    if pix.save(buf, "PNG"):
                        uri = "data:image/png;base64," + base64.b64encode(
                            bytes(buf.data())
                        ).decode("ascii")
                    buf.close()
        except Exception:  # noqa: BLE001 - 图标失败不影响列表
            uri = ""
        cls._MCP_ICON_CACHE[key] = uri
        return uri

    def _mcp_values(self) -> dict:
        bridge = self._mcp_bridge()
        values = {"mcp_global": bool(self.cfg.mcp_enabled.value)}
        if bridge is not None:
            for s in bridge._get_servers():
                name = s.get("name", "")
                if name:
                    values[f"mcp_on:{name}"] = bool(s.get("enabled", True))
        return values

    def _write_mcp_value(self, key: str, value: str) -> None:
        bridge = self._mcp_bridge()
        if bridge is None:
            return
        if key == "mcp_global":
            bridge._on_global_switch(str(value).lower() == "true")
            return
        if key.startswith("mcp_mode:"):
            bridge._on_mode_changed(key.split(":", 1)[1], value)
            return
        if key.startswith("mcp_on:"):
            bridge._on_enabled_changed(key.split(":", 1)[1], str(value).lower() == "true")
            return
        if key.startswith("mcp_cred:"):
            bridge._write_credential(key.split(":", 1)[1], value)

    def _mcp_action_dispatch(self, action: str) -> None:
        bridge = self._mcp_bridge()
        if bridge is None:
            return
        if action == "mcp:add":
            self.showAddCard.emit()
            return
        if action.startswith("mcp:edit:"):
            bridge._show_edit_dialog(action.split(":", 2)[2])
        elif action.startswith("mcp:delete:"):
            bridge._on_remove_server(action.split(":", 2)[2])
        elif action.startswith("mcp:authorize:"):
            bridge._on_authorize_server(action.split(":", 2)[2])
        elif action.startswith("mcp:cancel:"):
            bridge._on_cancel_authorize(action.split(":", 2)[2])
        elif action.startswith("mcp:unbind:"):
            bridge._on_unbind_server(action.split(":", 2)[2])
        elif action.startswith("mcp:getkey:"):
            bridge._open_get_url(action.split(":", 2)[2])

    # ── Hooks 页数据/动作（Servo 列表）───────────────────────

    def _hook_manager_of(self):
        bridge = self.__dict__.get("hookListCard")
        return getattr(bridge, "_hook_manager", None)

    def _hooks_schema(self) -> dict:
        from .hook_setting_card import (
            HOOK_EVENT_DISPLAY_NAMES,
            HOOK_EVENT_ORDER,
            hook_effective_command,
        )

        hm = self._hook_manager_of()
        grouped = hm.get_all_hooks_grouped() if hm is not None else {"plugin": {}, "skill": {}, "user": {}}

        source_tone = {"plugin": "plugin", "skill": "skill", "user": "user"}
        type_label = {"command": "CMD", "http": "HTTP", "python": "PY", "prompt": "PROMPT"}
        groups = []
        data_by_id = {}
        for event in HOOK_EVENT_ORDER:
            items = []
            for source in ("plugin", "skill", "user"):
                for hook in grouped.get(source, {}).get(event, []) or []:
                    hook = dict(hook)
                    hook_id = hook.get("id", "")
                    if not hook_id:
                        continue
                    hook["_event"] = event
                    hook["_source_type"] = source
                    data_by_id[hook_id] = hook
                    command = hook_effective_command(hook)
                    source_name = hook.get("_display_name") or ("自定义" if source == "user" else source)
                    if source == "user":
                        source_name = "自定义"
                    tags = [
                        {
                            "text": source_name[:14] + ("…" if len(source_name) > 14 else ""),
                            "tone": source_tone.get(source, "off"),
                            "title": source_name,
                            "wide": True,
                        },
                        {
                            "text": type_label.get(hook.get("type", "command"), str(hook.get("type", "")).upper()),
                            "tone": hook.get("type", "command"),
                        },
                    ]
                    matcher = hook.get("matcher", "") or ""
                    if matcher:
                        tags.append(
                            {
                                "text": matcher[:18] + ("…" if len(matcher) > 18 else ""),
                                "tone": "matcher",
                                "title": matcher,
                            }
                        )
                    if hook.get("commandWindows"):
                        tags.append({"text": "Win", "tone": "win"})
                    is_system = bool(hook.get("_is_system_plugin"))
                    actions = [
                        {"label": "编辑", "action": f"hook:edit:{hook_id}"},
                        {
                            "label": "删除",
                            "action": f"hook:delete:{hook_id}",
                            "danger": True,
                            "disabled": is_system,
                            "hint": "系统级 Hook 不可删除" if is_system else "",
                        },
                    ]
                    items.append(
                        {
                            "key": f"hook:{hook_id}",
                            "label": command,
                            "checked": bool(hook.get("enabled", True)),
                            "tags": tags,
                            "actions": actions,
                            "search": " ".join(
                                [
                                    event,
                                    HOOK_EVENT_DISPLAY_NAMES.get(event, ""),
                                    command,
                                    matcher,
                                    source_name,
                                    str(hook.get("type", "")),
                                ]
                            ),
                        }
                    )
            if items:
                groups.append(
                    {
                        "key": event,
                        "label": f"Event: {event}",
                        "badge": HOOK_EVENT_DISPLAY_NAMES.get(event, ""),
                        "items": items,
                    }
                )
        self._hook_data_by_id = data_by_id

        total = sum(len(g["items"]) for g in groups)
        off = sum(1 for g in groups for it in g["items"] if not it["checked"])
        return {
            "sections": [
                {
                    # 页面标题已是「Hooks」，区块不再重复一层标题
                    "title": "",
                    "desc": "按触发事件分组；开关即时生效，添加与编辑沿用原卡片",
                    "rows": [
                        {
                            "type": "hooks",
                            "key": "hooks_list",
                            "groups": groups,
                            "search_placeholder": "搜索事件 / 命令 / matcher / 来源",
                            "empty": "暂无 Hooks，点「添加」创建",
                            "add_label": "添加",
                            "add_action": "hook:add",
                            "total_text": f"共 {total} 个 · 停用 {off} 个",
                        }
                    ],
                }
            ]
        }

    def _hooks_values(self) -> dict:
        hm = self._hook_manager_of()
        if hm is None:
            return {}
        values = {}
        grouped = hm.get_all_hooks_grouped()
        for source in ("plugin", "skill", "user"):
            for hooks in (grouped.get(source) or {}).values():
                for hook in hooks or []:
                    hook_id = hook.get("id", "")
                    if hook_id:
                        values[f"hook:{hook_id}"] = bool(hook.get("enabled", True))
        return values

    def _write_hook_value(self, key: str, value: str) -> None:
        if not key.startswith("hook:"):
            return
        hook_id = key.split(":", 1)[1]
        enabled = str(value).lower() == "true"
        hm = self._hook_manager_of()
        if hm is None:
            return
        hm.toggle_hook_by_id(hook_id, enabled)
        self.hookToggled.emit(hook_id, enabled)

    def _hook_action_dispatch(self, action: str) -> None:
        if action == "hook:add":
            self.showAddHookCard.emit()
            return
        if action.startswith("hook:edit:"):
            self._hook_edit(action.split(":", 2)[2])
            return
        if action.startswith("hook:delete:"):
            self._hook_delete(action.split(":", 2)[2])

    def _hook_edit(self, hook_id: str) -> None:
        hook = (self.__dict__.get("_hook_data_by_id") or {}).get(hook_id)
        if hook is None:
            return
        self.showEditHookCard.emit(hook_id, dict(hook))

    def _hook_delete(self, hook_id: str) -> None:
        from PyQt5.QtGui import QCursor

        from ...common_dialogs import ConfirmDialog
        from ...simple_hover_tooltip import show_immediate_tooltip

        hm = self._hook_manager_of()
        if hm is None:
            return
        hook = (self.__dict__.get("_hook_data_by_id") or {}).get(hook_id) or {}
        if hook.get("_is_system_plugin"):
            show_immediate_tooltip(self, "系统级 Hook 不可删除", QCursor.pos(), duration_ms=1800)
            return

        from .hook_setting_card import (
            HOOK_EVENT_DISPLAY_NAMES,
            hook_effective_command,
        )

        event = hook.get("_event", "")
        command = hook_effective_command(hook)
        name = hook.get("statusMessage") or hook.get("name") or hook.get("description")
        content = f"确定删除「{name}」吗？" if name else "确定删除这条自动操作吗？"
        if event:
            content += f"\n触发时机　{HOOK_EVENT_DISPLAY_NAMES.get(event, event)}"
        if command:
            kind = {"python": "Python 脚本", "prompt": "提示词", "http": "请求地址"}.get(hook.get("type"), "命令")
            content += f"\n{kind}　{command[:60] + ('…' if len(command) > 60 else '')}"

        confirmed = [False]
        dialog = ConfirmDialog(
            title="删除钩子",
            content=content,
            confirm_text="删除",
            cancel_text="取消",
            parent=self.window(),
        )
        dialog.confirmed.connect(lambda: confirmed.__setitem__(0, True))
        dialog.exec_()
        if not confirmed[0]:
            return

        if not hm.delete_hook_by_id(hook_id):
            show_immediate_tooltip(self, "删除失败", QCursor.pos(), duration_ms=1800)
            return
        self._refresh_hooks_page()
        self.hooksChanged.emit()

    def _refresh_hooks_page(self) -> None:
        bridge = self.__dict__.get("hookListCard")
        if bridge is not None:
            bridge._refresh(reload=True)

    def _hook_add(
        self,
        event: str,
        command: str,
        matcher: str = "",
        hook_type: str = "command",
        enabled: bool = True,
        commandWindows: str = "",
        statusMessage: str = "",
    ) -> None:
        """添加新 hook（写入 user-custom hooks 文件；编辑卡保存路径复用）"""
        import json
        from uuid import uuid4

        hook_id = uuid4().hex
        hook_entry = {
            "id": hook_id,
            "type": hook_type,
            "command": command,
            "matcher": matcher or "",
            "enabled": enabled,
        }
        if commandWindows:
            hook_entry["commandWindows"] = commandWindows
        if statusMessage:
            hook_entry["statusMessage"] = statusMessage
        if hook_type == "python":
            hook_entry["function"] = command
        elif hook_type == "http":
            hook_entry["url"] = command
        elif hook_type == "prompt":
            hook_entry["prompt"] = command

        bridge = self.__dict__.get("hookListCard")
        config_file = getattr(bridge, "_hooks_config_file", None)
        if config_file is None:
            return
        config_file.parent.mkdir(parents=True, exist_ok=True)
        if config_file.exists():
            try:
                with open(config_file, "r", encoding="utf-8") as f:
                    config = json.load(f)
            except Exception:  # noqa: BLE001 - 损坏配置按空重建
                config = {}
        else:
            config = {"hooks": {}}
        raw_hooks = config.get("hooks", config)
        raw_hooks.setdefault(event, []).append({"matcher": matcher or "", "hooks": [hook_entry]})
        with open(config_file, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=2, ensure_ascii=False)

        hm = self._hook_manager_of()
        if hm is not None:
            hm.reload_global_hooks(str(config_file))
        self._refresh_hooks_page()
        self.hooksChanged.emit()

    def _lsp_items(self) -> list:
        from ....dependencies import lsp_settings

        try:
            servers = lsp_settings.server_status()
        except Exception as e:
            logger.debug(f"[LLMSettingsCard] LSP 状态不可用: {e}")
            return []
        items = []
        for server in servers:
            name = server["name"]
            exts = server["extensions"]
            installed = server["installed"]
            running = server["running"]
            if running:
                badge, tone = "运行中", "ok"
            elif not installed:
                badge, tone = "未安装", "warn"
            else:
                badge, tone = "未启动", "off"
            actions = []
            if not installed and server["can_install"]:
                actions.append({"label": "安装", "action": f"lsp_install:{name}"})
            gate = server["pending_key"]
            if gate and not running:
                actions.append({"label": "放行", "action": f"lsp_allow:{gate}"})
            items.append(
                {
                    "key": f"lsp:{name}",
                    "label": name,
                    "detail": ", ".join(exts),
                    "badge": badge,
                    "tone": tone,
                    "actions": actions,
                    "switch": False,
                }
            )
        return items

    def _lsp_schema(self) -> dict:
        items = self._lsp_items()
        rows = [
            {
                "type": "switch",
                "key": "lsp_auto_diag",
                "title": "自动诊断",
                "desc": "打开文件后自动请求语言服务器做诊断",
            }
        ]
        if items:
            rows.append(
                {
                    "type": "list",
                    "key": "lsp_servers",
                    "title": "语言服务器",
                    "items": items,
                }
            )
        else:
            rows.append(
                {
                    "type": "status",
                    "key": "lsp_empty",
                    "text": "暂无 LSP 服务器。安装带 LSP 能力的插件后会自动出现在这里。",
                }
            )
        # 页面标题已显示「LSP」，区块标题不再重复
        return {"sections": [{"title": "", "desc": "语言服务器状态、安装与门禁放行", "rows": rows}]}

    def _lsp_values(self) -> dict:
        return {"lsp_auto_diag": bool(self.cfg.lsp_auto_diagnose.value)}

    def _write_lsp_auto_diag(self, raw: str) -> None:
        value = str(raw).lower() == "true"
        if bool(self.cfg.lsp_auto_diagnose.value) != value:
            self.cfg.set(self.cfg.lsp_auto_diagnose, value, save=True)

    def _lsp_actions(self) -> dict:
        return {
            "lsp_refresh": self._lsp_refresh,
            "*": self._lsp_action_dispatch,
        }

    def _lsp_refresh(self) -> None:
        section = getattr(self, "lspWebSection", None)
        if section is not None:
            section.set_schema(self._lsp_schema())

    def _lsp_action_dispatch(self, action: str) -> None:
        """``lsp_install:名称`` / ``lsp_allow:gate_key`` 这类带参动作"""
        if action.startswith("lsp_install:"):
            self._lsp_install(action.split(":", 1)[1])
        elif action.startswith("lsp_allow:"):
            self._lsp_allow(action.split(":", 1)[1])

    def _lsp_install(self, name: str) -> None:
        """安装 LSP 服务器：复用原卡的 pip→uv 替换与确认框"""
        from ....qt.dialogs import Dialog
        from ....qt.info_bar import InfoBar, InfoBarPosition

        from ...tab_manager_window import TabManagerWindow

        from ....dependencies import lsp_settings

        hint = lsp_settings.install_hint(name)
        bar_parent = TabManagerWindow.get_instance() or self.window()
        if not hint:
            InfoBar.warning(
                title="安装命令不可用",
                content=f"LSP 服务器「{name}」未提供安装命令。",
                orient=Qt.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP,
                duration=5000,
                parent=bar_parent,
            )
            return
        import shutil

        cmd = hint
        if cmd.startswith("pip "):
            pkg = cmd[4:]
            if shutil.which("uv"):
                cmd = f"uv pip {pkg}"
            elif not shutil.which("pip"):
                cmd = f'"{sys.executable}" -m pip {pkg}'
        dialog = Dialog(
            f"安装 LSP 服务器 — {name}",
            f"即将在终端中执行以下安装命令：\n\n    {cmd}\n\n安装完成后请回到本页刷新。\n\n是否继续？",
            self.window(),
        )
        dialog.yesButton.setText("确定")
        dialog.cancelButton.setText("取消")
        dialog.setContentCopyable(True)
        if not dialog.exec_():
            return
        try:
            from ....dependencies import terminal_launcher

            terminal_launcher.launch_in_terminal(cmd)
        except Exception as e:  # noqa: BLE001 - 启动终端失败只提示
            logger.warning(f"[LLMSettingsCard] 启动安装终端失败: {e}")
            InfoBar.error(
                title="无法启动终端",
                content=str(e),
                position=InfoBarPosition.BOTTOM,
                duration=4000,
                parent=bar_parent,
            )

    def _lsp_allow(self, gate_key: str) -> None:
        """门禁放行：写白名单并尝试启动该服务器"""
        from ....dependencies import lsp_settings

        try:
            if not lsp_settings.approve_pending(gate_key):
                logger.debug("[LLMSettingsCard] LSP 确认已过期，刷新设置页")
        except Exception as e:
            logger.warning(f"[LLMSettingsCard] LSP 门禁写入失败: {e}")
        self._lsp_refresh()

    @staticmethod
    def _component_switches():
        from ....dependencies import component_switches

        return component_switches

    def _component_items(self, plugin: str, component: str) -> list:
        """某组件下的细项（含被停用的，从禁用集补回）"""
        from ....dependencies import component_items

        try:
            items = list(component_items.list_component_items(plugin, component))
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[LLMSettingsCard] 枚举细项失败 {plugin}:{component}: {e}")
            return []
        try:
            disabled = self._component_switches().disabled_items(plugin, component)
        except Exception:  # noqa: BLE001
            disabled = []
        if disabled:
            have = {it.id for it in items}
            for name in disabled:
                if name not in have:
                    items.append(component_items.ComponentItem(id=name))
            items.sort(key=lambda it: it.id)
        return items

    def _component_item_children(self, plugin: str, component: str) -> list:
        try:
            is_enabled = self._component_switches().item_filter(plugin, component)
        except Exception:  # noqa: BLE001
            is_enabled = None
        children = []
        for item in self._component_items(plugin, component):
            key = f"item:{plugin}:{component}:{item.id}"
            enabled = is_enabled(item.id) if is_enabled is not None else True
            children.append(
                {
                    "key": key,
                    "id": item.id,
                    "label": item.display_label,
                    "detail": item.description,
                    "switch": True,
                    "checked": enabled,
                }
            )
        return children

    def _write_component_value(
        self, tab_id: str, components: tuple, key: str, raw: str
    ) -> None:
        """开关回写：comp:插件:组件 / item:插件:组件:细项"""
        value = str(raw).lower() == "true"
        section = self.__dict__.get(f"{tab_id}WebSection")
        try:
            pm = self._component_switches()
            if key.startswith("comp:"):
                _, plugin, component = key.split(":", 2)
                if bool(pm.is_component_enabled(plugin, component)) == value:
                    return
                pm.set_component_enabled(plugin, component, value)
            elif key.startswith("item:"):
                _, plugin, component, item_id = key.split(":", 3)
                if bool(pm.is_item_enabled(plugin, component, item_id)) == value:
                    return
                if value and not pm.is_component_enabled(plugin, component):
                    # 组件整类关着时打开细项 → 连带开启组件，否则「开了没反应」
                    pm.set_component_enabled(plugin, component, True)
                    self._push_component_value(f"comp:{plugin}:{component}", True)
                pm.set_item_enabled(plugin, component, item_id, value)
            else:
                return
        except Exception as e:  # noqa: BLE001 - 写失败必须把开关拉回去
            logger.warning(f"[LLMSettingsCard] 写入组件开关失败 {key}: {e}")
            if section is not None:
                section.push_value(key, not value)
            return
        self._defer_plugin_hot_reload(key, value)

    def _push_component_value(self, key: str, value: bool) -> None:
        section = self._components_section_for(key)
        if section is not None:
            section.push_value(key, value)

    def _components_section_for(self, key: str):
        """按 comp:/item: 键里的组件名找到归属分页的网页区块"""
        parts = key.split(":")
        component = parts[2] if len(parts) > 2 else ""
        tab = "context" if component in ("context_tiers", "budget_resolvers") else component
        return self.__dict__.get(f"{tab}WebSection")

    def _defer_plugin_hot_reload(self, key: str, value: bool) -> None:
        """热重载挪到下一轮事件循环：同步做会卡住开关动画"""
        from PyQt5.QtCore import QTimer

        QTimer.singleShot(0, lambda: self._run_plugin_hot_reload(key, value))

    def _run_plugin_hot_reload(self, key: str, value: bool) -> None:
        self._suppress_plugin_changed = True
        try:
            from ....dependencies import ui_control

            if key.startswith("comp:"):
                _, plugin, component = key.split(":", 2)
                ui_control.on_plugin_component_toggled(plugin, component, value)
                # 开启方向热重载后工具注册才回来：重新枚举该组件细项
                if value:
                    self._push_component_items(plugin, component)
            elif key.startswith("item:"):
                _, plugin, component, item_id = key.split(":", 3)
                ui_control.on_plugin_item_toggled(plugin, component, item_id, value)
                self._push_component_items(plugin, component)
        except Exception as e:  # noqa: BLE001 - 热重载失败只记日志
            logger.warning(f"[LLMSettingsCard] 插件热重载失败 {key}: {e}")
        finally:
            self._suppress_plugin_changed = False

    def _push_component_items(self, plugin: str, component: str) -> None:
        """热重载后就地刷新该组件的细项（不整页重建，避免开关后页面闪一帧）"""
        section = self._components_section_for(f"comp:{plugin}:{component}")
        if section is None:
            return
        try:
            pm = self._component_switches()
            if not pm.is_component_enabled(plugin, component):
                return  # 关闭后工具已注销，枚举必为空，保留原列表
        except Exception:  # noqa: BLE001
            return
        section.set_children(
            f"comp:{plugin}:{component}", self._component_item_children(plugin, component)
        )

    # ── 技能页（Servo 渲染）─────────────────────────────────

    def _ensure_skills(self, force: bool = False) -> list:
        """技能发现缓存：扫盘约 90ms，只在首次/强制刷新时付"""
        if force or self._skills_cache is None:
            try:
                self._skills_cache = discover_skills()
            except Exception as e:  # noqa: BLE001 - 扫盘失败按空列表兜底
                logger.warning(f"[LLMSettingsCard] 技能发现失败: {e}")
                self._skills_cache = []
        return self._skills_cache

    def _skills_schema(self, *, overview: bool = False) -> dict:
        groups = build_skill_groups(self._ensure_skills())
        enabled = set(self.cfg.llm_enabled_skills.value or [])
        items = []
        total = 0
        on = 0
        for name, is_system, skills in groups:
            rows = []
            for skill in skills:
                checked = skill["name"] in enabled
                total += 1
                on += int(checked)
                rows.append(
                    {
                        "key": f"skill:{skill['name']}",
                        "label": skill["name"],
                        "detail": skill.get("description", ""),
                        "checked": checked,
                    }
                )
            items.append(
                {
                    "key": f"group:{name}",
                    "label": name,
                    "badge": "系统" if is_system else "用户",
                    "tone": "off" if is_system else "ok",
                    "items": rows,
                }
            )

        # 总览仅检索分组及启用状态，避免为不可见的徽标再次枚举技能和估算 token。
        if overview:
            return {"sections": [{"rows": [{"type": "groups", "key": "skills", "groups": items}]}]}

        if not items:
            rows = [
                {
                    "type": "status",
                    "key": "empty",
                    "text": "暂无技能。安装带技能的插件后会自动出现在这里。",
                }
            ]
        else:
            rows = [
                {
                    "type": "badge",
                    "key": "skills_summary",
                    "label": "已启用",
                    "text": self._skills_summary_text(on, total),
                    "tone": "ok",
                },
                {
                    "type": "groups",
                    "key": "skills",
                    "search_placeholder": "搜索技能名 / 描述 / 来源",
                    "total_text": f"{total} 个技能 · {len(items)} 个来源",
                    "empty": "没有匹配的技能",
                    "groups": items,
                },
            ]
        # 页面标题已显示「技能」，区块标题不再重复
        return {"sections": [{"title": "", "desc": "选择要注入的技能", "rows": rows}]}

    def _skills_summary_text(self, on: int, total: int) -> str:
        enabled = list(self.cfg.llm_enabled_skills.value or [])
        tokens = estimate_enabled_skills_tokens(enabled) if enabled else 0
        return f"{on}/{total} · ~{tokens:,} tokens"

    def _skill_detail(self, name: str) -> dict:
        """技能详情：SKILL.md 渲染后的 HTML + 目录内配套文件清单"""
        from pathlib import Path

        entry = next((s for s in self._ensure_skills() if s["name"] == name), None)
        if entry is None:
            return {"error": "技能不存在"}
        if not entry.get("path"):
            return {"error": "技能目录不存在"}
        root = Path(entry["path"])
        if not root.is_dir():
            return {"error": "技能目录不存在", "path": str(root)}
        md_file = root / "SKILL.md"
        if not md_file.is_file():
            md_file = root / "skill.md"
        content = ""
        if md_file.is_file():
            try:
                content = md_file.read_text(encoding="utf-8")
            except Exception as e:  # noqa: BLE001
                content = f"读取技能内容失败：{e}"
        return {
            "name": name,
            "description": entry.get("description", ""),
            "path": str(root),
            "skill_md": md_file.name if md_file.is_file() else "SKILL.md",
            "text": content,
            "html": self._render_skill_markdown(content, root),
            "files": self._skill_files(root),
        }

    def _skill_action(self, action: str) -> None:
        """技能详情里的外链：交给系统浏览器，不在设置页内导航"""
        if not action.startswith("skill:open:"):
            return
        url = action[len("skill:open:") :]
        if not url.lower().startswith(("http://", "https://", "mailto:")):
            return
        try:
            import webbrowser

            webbrowser.open(url)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[LLMSettingsCard] 打开链接失败 {url}: {e}")

    def _skill_file(self, name: str, rel: str) -> dict:
        """读取技能目录内单个文件（文本预览，256KB 上限，二进制不返回内容）"""
        from pathlib import Path

        entry = next((s for s in self._ensure_skills() if s["name"] == name), None)
        if entry is None:
            return {"error": "技能不存在"}
        if not entry.get("path"):
            return {"error": "技能目录不存在"}
        root = Path(entry["path"]).resolve()
        target = (root / rel).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            return {"error": "非法路径"}
        if not target.is_file():
            return {"error": "文件不存在"}
        try:
            size = target.stat().st_size
        except OSError:
            size = 0
        if size > 256 * 1024:
            return {"size": size, "truncated": True, "text": ""}
        suffix = target.suffix.lower()
        if suffix in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp"}:
            import base64

            mimes = {
                ".png": "image/png",
                ".jpg": "image/jpeg",
                ".jpeg": "image/jpeg",
                ".gif": "image/gif",
                ".webp": "image/webp",
                ".svg": "image/svg+xml",
                ".bmp": "image/bmp",
            }
            data = target.read_bytes()
            mime = mimes.get(suffix, "application/octet-stream")
            return {
                "size": size,
                "image": f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}",
            }
        data = target.read_bytes()
        if b"\x00" in data[:4096]:
            return {"size": size, "binary": True}
        text = data.decode("utf-8", errors="replace")
        result = {"size": size, "text": text}
        if suffix in {".md", ".markdown"}:
            result["html"] = CapabilityActions._render_skill_markdown(text, root)
        return result

    @staticmethod
    def _render_skill_markdown(text: str, root=None) -> str:
        """SKILL.md → 净化后的 HTML（去掉 frontmatter 与 style/script，内联本地图片）"""
        from html import escape

        from .skill_preview import skill_markup

        body = text or ""
        if body.startswith("---"):
            end = body.find("---", 3)
            if end >= 0:
                body = body[end + 3 :].lstrip("\n")
        try:
            html = skill_markup(body)
        except Exception:  # noqa: BLE001 - 渲染失败退回纯文本
            return f"<pre>{escape(body)}</pre>"
        try:
            from ...card_render_core import _sanitize_widget_html

            html = _sanitize_widget_html(html) or f"<pre>{escape(body)}</pre>"
        except Exception:  # noqa: BLE001 - 净化器不可用时只给纯文本
            return f"<pre>{escape(body)}</pre>"
        if root is not None:
            html = CapabilityActions._inline_skill_images(html, root)
        return html

    @staticmethod
    def _inline_skill_images(html: str, root) -> str:
        """把技能目录内的相对图片改成 data URI（Servo 文档在临时目录，相对路径取不到）"""
        import base64
        import re
        from pathlib import Path
        from urllib.parse import unquote

        if not re.search(r"<img\b", html, re.I):
            return html
        try:
            base = Path(root).resolve()
        except Exception:  # noqa: BLE001
            return html
        mimes = {
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".gif": "image/gif",
            ".webp": "image/webp",
            ".svg": "image/svg+xml",
            ".bmp": "image/bmp",
        }
        pattern = re.compile(r'(<img\b[^>]*\bsrc=["\'])([^"\']+)(["\'])', re.I)

        def repl(match):
            src = unquote(match.group(2))
            if src.startswith(("data:", "http://", "https://", "file:", "//")):
                return match.group(0)
            try:
                path = (base / src).resolve()
                path.relative_to(base)
                if not path.is_file() or path.stat().st_size > 2 * 1024 * 1024:
                    return match.group(0)
                mime = mimes.get(path.suffix.lower())
                if not mime:
                    return match.group(0)
                data = base64.b64encode(path.read_bytes()).decode("ascii")
                return f"{match.group(1)}data:{mime};base64,{data}{match.group(3)}"
            except Exception:  # noqa: BLE001 - 单张图失败不影响正文
                return match.group(0)

        return pattern.sub(repl, html)

    def _skill_files(self, root) -> list:
        """技能目录内文件清单（相对路径 + 字节数，最多 1000 个）

        隐藏目录和 __pycache__ 不进入清单。根目录 mtime + 5s TTL 在实例上缓存。
        """
        import time
        from pathlib import Path

        from .skill_preview import scan_skill_files

        try:
            root = Path(root)
            try:
                root_mtime = root.stat().st_mtime_ns
            except OSError:
                root_mtime = 0
            now = time.monotonic()
            cache = self.__dict__.setdefault("_skill_files_cache", {})
            cached = cache.get(str(root))
            if cached is not None and (len(cached) != 4 or cached[0] != root_mtime or now - cached[1] >= 5.0):
                cached = None
            if cached is not None and not cached[3]:
                return cached[2]

            # 新建文件可能与上次写入落在同一文件系统时钟刻度。首次越过该窗口时再核对一次。
            recent = abs(time.time_ns() - root_mtime) < 2_000_000_000
            files = scan_skill_files(root)
            if cached is not None and files == cached[2]:
                files = cached[2]
                now = cached[1]
            if cached is None and len(cache) >= 16:
                cache.clear()
            cache[str(root)] = (root_mtime, now, files, recent)
            return files
        except Exception:  # noqa: BLE001 - 目录不可读时返回空清单
            return []

    def _refresh_skills_summary(self) -> None:
        section = self.__dict__.get("skillsWebSection")
        if section is None:
            return
        enabled = set(self.cfg.llm_enabled_skills.value or [])
        skills = self._ensure_skills()
        on = sum(1 for s in skills if s["name"] in enabled)
        section.set_badge("skills_summary", self._skills_summary_text(on, len(skills)), "ok")

    def _write_skill_value(self, key: str, raw: str) -> None:
        """技能开关回写：skill:<name> → LLM.EnabledSkills 列表"""
        if not key.startswith("skill:"):
            return
        name = key.split(":", 1)[1]
        enabled = str(raw).lower() == "true"
        values = list(self.cfg.llm_enabled_skills.value or [])
        if enabled and name not in values:
            values.append(name)
        elif not enabled and name in values:
            values.remove(name)
        else:
            return
        try:
            self.cfg.set(self.cfg.llm_enabled_skills, values, save=False)
        except Exception as e:  # noqa: BLE001 - 写失败把开关拉回去
            logger.warning(f"[LLMSettingsCard] 写入技能开关失败 {name}: {e}")
            section = self.__dict__.get("skillsWebSection")
            if section is not None:
                section.push_value(key, not enabled)
            return
        self._skills_save_timer().start()
        self._refresh_skills_summary()

    def _skills_save_timer(self):
        """技能开关落盘防抖：连续切换只全量写一次配置"""
        timer = self._skills_save_timer_obj
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(500)
            timer.timeout.connect(self._save_skills_config)
            self._skills_save_timer_obj = timer
        return timer

    @staticmethod
    def _save_skills_config() -> None:
        try:
            base_settings().save()
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[LLMSettingsCard] 保存技能配置失败: {e}")



class LLMSettingsCard(SystemCardFrame, CapabilityActions):
    """大模型设置卡片 - 固定边框 + 垂直列表布局"""

    # 热更新只回放构建阶段的展示属性，以及这两个控件的样式。保留搜索框、页面和信号。
    live_ui_builders = ("_setup_content", "_build_side_nav")
    live_ui_styles = (("_nav_search", "_nav_search_style"), ("_nav_frame", "_nav_frame_style"))

    # 左侧导航分组：(分组标题, ((tab_id, 显示名, 图标源), ...))
    # 图标源：字符串 → 主题感知资源图标 get_icon(name)；AppIcon 枚举 → 内置图标
    # 「插件」项按注册卡片动态显隐（_sync_plugin_nav_visibility）；
    # 插件注册的独立配置大 tab（register_settings_tab）动态插到「插件」项之后
    NAV_GROUPS = (
        (
            "账户",
            (("personal", "个人信息", AppIcon.PEOPLE),),
        ),
        (
            "模型与对话",
            (
                ("provider", "供应商", "大模型"),
                ("context", "上下文", "上下文"),
            ),
        ),
        (
            "插件与集成",
            (
                ("plugins", "插件设置", AppIcon.APPLICATION),
            ),
        ),
        (
            "界面",
            (
                ("appearance", "外观", "主题风格"),
                ("render", "渲染", AppIcon.SPEED_HIGH),
            ),
        ),
        (
            "系统",
            (
                ("common", "通用", AppIcon.SETTING),
                ("security", "安全中心", "锁定"),
                ("update", "更新", AppIcon.UPDATE),
            ),
        ),
    )

    # 搜索常用设置词无需提前构造各页的卡片。
    _NAV_KEYWORDS = {
        "personal": "个人 昵称 账户 云同步 账号 Gitee GitHub 登录 OAuth 头像 手动同步 API Key 加密方式 密钥",
        "provider": "模型 API Key 密钥 供应商 服务商 刷新模型缓存 模型目录 添加供应商 默认模型 切换模型 大模型",
        "context": "预算 截断 压缩 落盘 Token 上下文长度",
        "plugins": "plugin 配置 权限 插件管理",
        "appearance": "排版",
        "render": "Servo 网页内核 桌面图形 完整参数 手动重启",
        "security": "备份 快照 清理",
        "update": "版本 软件升级",
    }

    # 导航过滤和页内跳转共用同一组关键词，不用为了搜索提前创建 WebView。
    # 每条路径由分组、可见标题、额外关键词组成，禁止读取实际设置值。
    _PROVIDER_CONNECTION = ("添加供应商", "自定义供应商", "基础连接")
    _PROVIDER_MODELS = ("添加供应商", "自定义供应商", "模型")
    _NAV_ROWS = {
        "context": {
            "stage:ingest": ("", "工具结果入库", "处理步骤"),
            "stage:send": ("", "发送前", "处理步骤"),
            "page:budget": ("", "预算触发", "阈值模块"),
            "resolver": ("预算触发", "预算策略", "预算解析器"),
            "sample": ("工具结果入库", "试跑样例", "系统样例"),
            "reset": ("", "撤销更改", "撤销草稿"),
            "apply": ("", "应用更改", "应用草稿"),
        },
        "provider": {
            "add_provider": ("", "添加供应商", "新增供应商 配置模型 接入模型 添加服务商"),
            "catalog_refresh": ("", "刷新模型缓存", "模型目录"),
            "provider_search": ("", "搜索供应商 / 模型", "查找模型"),
            "add_custom": ("添加供应商", "自定义供应商", "自定义接入"),
            "pe:field:provider_type": (_PROVIDER_CONNECTION, "供应商类型", ""),
            "pe:field:config_name": (_PROVIDER_CONNECTION, "配置名称", ""),
            "pe:field:api_url": (_PROVIDER_CONNECTION, "API URL", "接口地址 API地址 Base URL 模型地址 服务器地址"),
            "pe:field:api_key": (_PROVIDER_CONNECTION, "API Key", "密钥 API密钥 模型密钥"),
            "pe:field:capability": (_PROVIDER_CONNECTION, "能力类型", ""),
            "pe:field:auto_refresh": (_PROVIDER_MODELS, "自动刷新模型", "模型管理"),
            "pe:field:health_check": (_PROVIDER_MODELS, "健康检查", ""),
            "pe:fetch": (_PROVIDER_MODELS, "获取模型列表", "拉取模型"),
            "pe:model:search": (_PROVIDER_MODELS, "搜索模型", ""),
            "pe:model:add": (_PROVIDER_MODELS, "添加模型", "模型名称"),
        },
        "personal": {
            "personal_name": ("", "本机昵称", "编辑昵称 用户名"),
            "usage": ("", "Token 用量", "用量统计 查看用量 使用量"),
            "auto_sync": ("", "自动同步", "配置同步"),
            "secret_mode": ("", "API Key 加密方式", "保存方式 密钥 系统钥匙串 密码加密"),
            "cloud_sync": ("", "账户云同步", "账号 登录 账号登录 账户登录 Gitee GitHub OAuth 手动同步"),
        },
        "appearance": {
            "theme_mode": (
                "",
                "外观模式",
                "深色模式 暗色模式 黑暗模式 夜间模式 浅色模式 亮色模式 跟随系统 深色主题 浅色主题 系统主题",
            ),
            "theme_style": ("", "主题风格", "皮肤 配色 切换主题 更换主题"),
            "ui_font": ("排版", "界面字体", ""),
            "llm_font": ("排版", "对话字体", "聊天字体"),
            "font_size": ("排版", "界面字号", "字体大小 文字大小"),
            "chat_width": ("排版", "对话区宽度", "聊天宽度"),
            "startup_animation": ("动效", "启动动画", ""),
            "early_entry": ("动效", "就绪后提前进入主窗口", ""),
            "motion": ("动效", "始终播放动效", ""),
            "music_volume": ("主题音乐", "音量", "主题音乐 背景音乐"),
            "music_tracks": ("主题音乐", "曲目", "歌单"),
        },
        "common": {
            "workspaces_dir": ("项目与工作区", "默认项目目录", "工作目录 工作区路径 项目路径 项目文件夹 默认文件夹"),
            "lock_screen_remote": ("启动与运行", "锁屏远程", ""),
            "auto_start": ("启动与运行", "开机自启", "开机启动 开机自动启动"),
            "single_instance": ("启动与运行", "单实例限制", ""),
            "message_identity": ("消息与输入", "消息身份行", ""),
            "visual_preference": ("消息与输入", "可视化倾向", "截图 录屏 图片 视频 预览 成果 文字汇报"),
            "qt_renderer": ("消息与输入", "纯 Qt 消息渲染（实验）", "纯 Qt 消息渲染"),
            "agent_runtime": ("消息与输入", "主智能体运行时", "Agent Runtime Fox 内置 引擎"),
            "busy_enter": (
                "消息与输入",
                "繁忙时 Enter 键行为",
                "回车发送 发送方式 回车换行 插话发送 排队发送 消息队列",
            ),
            "notify_enabled": ("系统通知", "智能体完成通知", "系统通知 消息提醒 消息通知 桌面通知"),
            "notify_skip_focused": ("系统通知", "窗口在焦点时不通知", ""),
            "notify_sound": ("系统通知", "通知提示音", "试听 音效 通知声音 提醒声音 消息声音 静音"),
            "crash_notify": ("系统通知", "崩溃通知", ""),
            "session_auto_archive_days": ("会话与归档", "闲置会话自动归档", ""),
        },
        "security": {
            "sandbox_state": ("", "执行前检查状态", ""),
            "approval_mode": ("审批策略", "处理方法", "审批策略 人工审批 AI 审批 操作审批 工具审批"),
            "approval_model": ("审批策略", "审核模型", ""),
            "approval_timeout": ("审批策略", "超时时间", "审批"),
            "approval_action": ("审批策略", "超时处理", ""),
            "sandbox_enabled": ("检查项", "工具执行前检查", "沙箱 工具安全"),
            "delete_protection": ("检查项", "删除保护", ""),
            "network_enabled": ("检查项", "网络外传检测", ""),
            "path_whitelist": ("名单规则", "写入白名单", ""),
            "path_blacklist": ("名单规则", "文件黑名单", ""),
            "blacklist_domains": ("名单规则", "网络域名黑名单", ""),
            "allow_prefixes": ("名单规则", "命令允许前缀", ""),
            "confirm_prefixes": ("名单规则", "命令确认前缀", ""),
            "trash_enabled": ("备份与恢复", "删除前移入垃圾桶", ""),
            "backup_limit_mb": ("备份与恢复", "备份容量上限", ""),
            "sys_tools_bypass": ("检查项", "系统级工具豁免", ""),
            "delete_exempt": ("备份与恢复", "删除豁免路径", ""),
            "open_backup_dir": ("备份与恢复", "原文件备份", "备份文件夹"),
            "clean_backups": ("备份与恢复", "清理备份文件", ""),
            "open_snapshot_dir": ("备份与恢复", "删除类备份（垃圾箱）", "快照目录 回收站 垃圾桶目录"),
            "clear_snapshots": ("备份与恢复", "清空快照", ""),
            **(
                {
                    "windows_file_access": ("执行限制", "内置文件工具", "文件访问权限"),
                    "job_memory_mb": ("执行限制", "单进程内存上限", ""),
                    "job_active_process": ("执行限制", "进程数上限", ""),
                    "job_cpu_time_ms": ("执行限制", "进程树 CPU 时间上限", ""),
                }
                if sys.platform == "win32" else {"os_level": ("执行限制", "文件访问权限", "只读 可写 禁网")}
            ),
        },
        "render": {
            "render_state": ("", "待生效变更", ""),
            "render_summary": ("", "当前图形后端", "默认网页内核"),
            "share_gl": ("", "共享 Qt 图形上下文", "OpenGL"),
            "restart_app": ("", "手动重启", "立即重启"),
            "copy_render": ("", "完整参数", "复制参数"),
            "reset_render": ("", "恢复默认", "重置渲染"),
            **({"render_backend": ("", "Windows 图形后端", "图形驱动")} if sys.platform == "win32" else {}),
        },
        "update": {
            "version_info": ("", "当前版本", "版本号 软件版本 关于 DriFox 插件接口版本"),
            "auto_check_update": ("", "自动更新检查", "自动检查更新 检查新版本"),
            "allow_beta_update": ("", "接收 Beta 版更新", "预览版"),
            "update_proxy_mode": (
                "下载代理",
                "代理方式",
                "下载代理 网络代理 系统代理 直连 跟随系统 加速前缀 手动代理 设置代理",
            ),
            "check_update": ("", "检查更新", "手动检查更新 软件更新"),
            "open_changelog": ("", "更新日志", "发版日志 版本说明 更新内容"),
        },
    }

    _autostart_toggling = False  # 类级防重入标志
    _last_change_type: str | None = None  # "theme" | "font_family" | "font_size" | None(=全部)
    # 隐藏期主题刷新补刷协议标记（见 showEvent / GlobalCardController.refresh_theme_styles）。
    # 类级默认值必需：门控方用 hasattr 探测协议，实例属性首次赋值前 hasattr 为 False，
    # 会导致隐藏门控失效（2026-10-10 实测 gcc 门控因此未生效，226ms 白付）。
    _theme_needs_refresh: bool = False
    # 整窗显示模式（系统设置覆盖整个窗口）的类级默认
    manages_popup_transition = True
    _fullwindow_mode: bool = False
    _NAV_WIDTH_MIN = 180
    _NAV_WIDTH_MAX = 208
    _FULLWINDOW_NAV_WIDTH = 240
    # 右侧各分页的最大内容宽度（px）：行式配置页窄一些阅读更集中，
    # 网格/两栏工作台宽一些才能舒展；超过后整页内容水平居中。
    _PAGE_MAX_WIDTHS = {
        "render": 680,
        "update": 800,
        "common": 880,
        "security": 960,
        "personal": 900,
        "appearance": 1080,
        "provider": 1080,
        "context": 1200,
        "plugins": 1120,
    }
    _DEFAULT_PAGE_MAX_WIDTH = 960
    # 插件分区指纹的类级默认：`__new__` 造的桩（测试 fixture）不跑 __init__，
    # QObject 未初始化时读实例属性会抛 RuntimeError 而非 AttributeError → 必须给默认值
    _plugin_cards_sig: tuple | None = None
    # 同上：__new__ 桩（测试 fixture）不走 __init__，读该实例属性需类级默认兜底
    _plugin_cards_built: bool = False
    # 热重载事件在面板不可见时不能丢：热重载可能只改了插件设置卡实现或
    # config_schema，清单签名不变，下次打开设置的非 force reload 会判定
    # 「无变化」跳过重建。置脏后由 rebuild_plugin_cards 消费为强制重建。
    _plugin_refresh_pending: bool = False
    # 组件开关自身会广播 plugin_changed；已就地更新细项，不能再排一轮整页重建
    _suppress_plugin_changed: bool = False
    # 懒构造分页 → 构造方法：首开不同步构建（~340ms 主体），见 _setup_content 注释
    _LAZY_PAGE_BUILDERS = {
        "common": "_build_common_page",
        "render": "_build_render_page",
        "security": "_build_security_page",
        "appearance": "_build_appearance_page",
        "update": "_build_update_page",
        "context": "_build_context_page",
    }
    closed = pyqtSignal()
    configChanged = pyqtSignal()
    # 离开供应商页/重新显示设置卡时通知控制器清理页内视图
    providerInlineLeaveRequested = pyqtSignal()
    # 表单内点返回：按来源回到供应商墙或列表
    providerInlineBackRequested = pyqtSignal()
    # 模型目录后台刷新完成（工作线程信号转回主线程）
    modelCatalogRefreshDone = pyqtSignal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.set_icon_svg("配置管理")
        self.set_title_text("系统设置")
        self.setMinimumHeight(250)  # 自适应窗口高度，showEvent 会自动设置 maximumHeight

        self.cfg = base_settings()

        # 左侧导航 + 右侧分页：分区归属见 _setup_content
        self._current_tab = "personal"
        self._fullwindow_mode = False
        self._nav_frame = None  # _build_side_nav 中创建
        # 插件设置分区指纹：清单未变时跳过「销毁 + 重建」整片插件卡
        # （历史上每次打开设置面板都无条件重建，见 rebuild_plugin_cards）
        self._plugin_cards_sig = None
        # 插件设置分区是否已真正实例化（未实例化时只同步导航显隐，不构造 widget）
        self._plugin_cards_built = False
        # 不可见期收到的热重载事件（见 _on_plugin_changed / rebuild_plugin_cards）
        self._plugin_refresh_pending = False
        # 插件注册的独立设置大 tab：当前挂载清单与已实例化页面（懒构造，见
        # _sync_plugin_tabs / _build_plugin_tab_page）
        self._plugin_tab_infos: dict = {}
        self._plugin_tab_pages: dict = {}
        # 已"就绪"的分页（首次进入时付一次性准备成本，见 _ensure_page_ready）
        self._page_ready: set[str] = set()
        # 技能发现缓存（能力管理页复用 CapabilityActions 技能方法）
        self._skills_cache: list | None = None
        self._skills_save_timer_obj = None

        self._setup_content()

        # 初始化时应用配置中的字体大小和主题样式
        QTimer.singleShot(0, self._refresh_appearance_from_config)
        # 首屏默认展开个人信息
        # ★ 守卫：测试/快速销毁场景下回调泵出时 popup C++ 对象可能已删
        # （构造越快回调越晚于销毁，2026-10-30 实测 QVBoxLayout deleted）
        QTimer.singleShot(0, self._expand_personal_page_on_ready)

    def _expand_personal_page_on_ready(self):
        """singleShot 兜底：展开个人信息页（对象已销毁时静默跳过）"""
        try:
            self._expand_page_cards("personal")
        except RuntimeError:
            return  # C++ 对象已销毁（deleteLater 后事件泵送触发）

    def _setup_content(self):
        content_layout = self.content_layout
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)

        # ── 主体：左侧导航 + 右侧分页 ──
        body = QWidget(self)
        body_layout = QHBoxLayout(body)
        body_layout.setContentsMargins(8, 4, 12, 8)
        body_layout.setSpacing(18)
        self._body_layout = body_layout
        body_layout.addWidget(self._build_side_nav())

        self._pages_stack = QStackedWidget(self)
        self._page_widgets = {}
        self._page_layouts = {}
        # 首屏、供应商控制器及插件回退页需要常驻，其余滚动区与内容一起按需创建。
        for tab_id in ("personal", "provider", "plugins"):
            self._ensure_page_container(tab_id)
        # 页标题固定在滚动区上方，插件工作区共用此处的导航返回入口。
        self._back_btn = QToolButton(self)
        self._back_btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self._back_btn.setIcon(AppIcon.RETURN.qicon())
        self._back_btn.setIconSize(QSize(16, 16))
        self._back_btn.setText("显示设置导航")
        self._back_btn.setFixedHeight(32)
        self._back_btn.setCursor(Qt.PointingHandCursor)
        self._back_btn.setStyleSheet(self._back_btn_style())
        self._back_btn.hide()
        self._back_btn.clicked.connect(self._toggle_plugin_navigation)
        self._page_title = QLabel(self)
        self._page_title.setTextFormat(Qt.PlainText)
        self._page_title.setStyleSheet(self._page_title_style())
        bar_layout = QHBoxLayout()
        bar_layout.setContentsMargins(6, 8, 8, 8)
        bar_layout.setSpacing(12)
        bar_layout.addWidget(self._back_btn, 0)
        bar_layout.addWidget(self._page_title, 1)
        # 顶部条成容器：全宽模式把两个控件搬进插件页左栏，容器自身隐藏
        self._page_bar = QWidget(self)
        self._page_bar.setLayout(bar_layout)
        self._bar_layout = bar_layout
        pages_column = QWidget(self)
        self._pages_column = pages_column
        pages_col_layout = QVBoxLayout(pages_column)
        pages_col_layout.setContentsMargins(0, 0, 0, 0)
        pages_col_layout.setSpacing(4)
        pages_col_layout.addWidget(self._page_bar)
        pages_col_layout.addWidget(self._pages_stack, 1)
        pages_column.installEventFilter(self)
        body_layout.addWidget(pages_column, 1)
        content_layout.addWidget(body)
        # 插件页专用：锁住设置卡整体滚动，滚动只发生在左列表/右详情各自区内
        self._content_height_lock = _ContentHeightLock(self.scroll_area, self)
        self._update_nav_styles()

        # ════ 个人信息页 ════
        from .personal_info_page import PersonalInfoPage
        from .secret_mode_card import SecretModeSettingCard

        self.personalInfoPage = PersonalInfoPage(self)
        self._page_layouts["personal"].addWidget(self.personalInfoPage)
        # 与供应商页相同的原生加密控制器仅驻留本页，表面由同一云同步面板绘制。
        self.secretModeCard = SecretModeSettingCard(self)
        self.secretModeCard.setObjectName("personalCloudEncryptionController")
        self.secretModeCard.hide()
        self.personalInfoPage.bind_secret_mode_card(self.secretModeCard)
        self._page_layouts["personal"].addStretch(1)

        # ════ 服务商页 ════
        from .web_settings_page import SettingsWebPage

        provider_layout = self._page_layouts["provider"]

        # 供应商列表：Servo 渲染
        self.llmProviderCard = _ProviderListBridge(self)
        self.providerWebSection = SettingsWebPage(
            {"sections": []},
            values_provider=lambda: {},
            writers={"*": self._provider_write_value},
            actions={"*": self._provider_action_dispatch},
            defer_load=True,
            parent=self,
        )
        provider_layout.addWidget(self.providerWebSection)
        # 列表 / 供应商墙 / 编辑表单全部在同一个 Web 文档内切换，不再建 Qt 二级视图
        self._provider_inline_active = False
        self._active_provider_form = None
        self._provider_view_request = "list"
        self._catalog_busy = False
        self._catalog_refresh_seq = 0
        loaded = getattr(self.providerWebSection, "documentLoaded", None)
        if loaded is not None:
            loaded.connect(self._on_provider_web_loaded)
        self.modelCatalogRefreshDone.connect(self._on_model_catalog_refreshed)
        provider_layout.addStretch(1)

        # ════ 通用/渲染/安全中心/外观/更新 五页懒构造 ════
        # 首开设置卡只同步构建 provider + 插件类轻页（首屏必需或骨架轻量）；
        # 上述五页合计 ~300ms（2026-10-30 watchdog 现场 514ms 的主体），挪到
        # 首次进页（_ensure_page_ready）或显示后空闲帧（_prefetch_pages 错峰）。

        # ════ 插件设置页（主从：全部插件清单 + 配置/权限/关于 详情）════
        # 容器也下沉懒建（实测 5.7ms + 筛选 chips 一片控件）：首次进入插件页时
        # 由 rebuild_plugin_cards → _ensure_plugins_page 建，随即 reload 列表数据。
        self.pluginSettingsPage = None
        self._plugin_cards_widget = None  # 兼容既有可见性控制（未建时为 None）
        # 左侧导航：按「有无插件」显隐（只查清单不构造行；列表数据延迟到
        # 首次进入该页 reload，见 _ensure_page_ready）
        self._sync_plugin_nav_visibility()
        # 插件注册的独立设置大 tab：同步导航按钮与分页（懒实例化）
        self._sync_plugin_tabs()

        # 连接信号
        # 注意：只有真正影响外观的变更才走 _on_config_changed（触发全量刷新）
        from ....dispatch import watch_setting

        for item in (self.cfg.ui_font_family, self.cfg.llm_font_family, self.cfg.ui_font_size, self.cfg.ui_theme_style):
            watch_setting(item, self._on_config_changed)
        self.cfg.ui_light_mode.valueChanged.connect(self._on_light_mode_changed)
        self.cfg.llm_api_enabled.valueChanged.connect(self._on_llm_api_enabled_changed)
        self.cfg.llm_api_port.valueChanged.connect(self._on_llm_api_port_changed)

        # 列表形式配置卡片手风琴：展开一个时自动收起其他
        # 懒构造页的卡片在各自 builder 里经 _register_list_card 增量补入
        # 供应商/MCP/Hooks 列表均已迁 Servo，当前没有 Qt 手风琴卡
        self._list_cards = []
        self._apply_list_accordion()
        self._sync_page_column_width()

    # ── 供应商页数据/动作（Servo 列表）───────────────────────

    _PROVIDER_ICON_CACHE: dict = {}

    # ── 供应商页内视图（列表 ↔ 供应商墙 ↔ 编辑表单，全在一个 Web 页内）──

    def provider_web_page(self):
        return self.__dict__.get("providerWebSection")

    def _call_provider_view(self, view: str) -> None:
        web = self.provider_web_page()
        if web is None:
            return
        try:
            web.call_js("__setProviderView", view if view in ("list", "wall") else "list")
        except Exception as e:  # noqa: BLE001 - 页面尚未就绪时由 documentLoaded 恢复
            logger.debug(f"[ProviderPage] 切换视图失败: {e}")

    def _on_provider_web_loaded(self, ok: bool) -> None:
        if not ok:
            return
        form = self.__dict__.get("_active_provider_form")
        if form is not None and not getattr(form, "_disposed", False):
            try:
                form.activate_embedded()
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[ProviderPage] 恢复表单失败: {e}")
            return
        req = self.__dict__.get("_provider_view_request") or "list"
        if req in ("wall", "list"):
            self._call_provider_view(req)

    def show_provider_wall(self) -> None:
        """同一 Web 页切到供应商墙视图（搜索框位置不变）。"""
        self.close_provider_form()
        self._provider_view_request = "wall"
        bridge = self._provider_bridge()
        if getattr(bridge, "wall_pending", False) and not bridge._warming_registry:
            bridge._refresh_items()
        self._provider_inline_active = True
        self._call_provider_view("wall")
        self._scroll_provider_page_to_top()

    def show_provider_list(self) -> None:
        self.close_provider_form()
        self._provider_view_request = "list"
        self._provider_inline_active = False
        self._call_provider_view("list")
        self._scroll_provider_page_to_top()

    def open_provider_form(self, form) -> None:
        """把供应商编辑表单渲染进同一个 Web 页（不创建独立 WebView/Qt 页）。"""
        self.close_provider_form()
        self._active_provider_form = form
        self.providerWebSection.set_viewport_scroll(True)
        self._provider_view_request = "form"
        self._provider_inline_active = True
        try:
            form.activate_embedded()
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[ProviderPage] 打开表单失败: {e}")
        self._scroll_provider_page_to_top()

    def close_provider_form(self) -> None:
        form = self.__dict__.get("_active_provider_form")
        self._active_provider_form = None
        if form is None:
            return
        self.providerWebSection.set_viewport_scroll(False)
        dispose = getattr(form, "dispose", None)
        if callable(dispose):
            try:
                dispose()
            except Exception:  # noqa: BLE001 - 析构路径不阻断切换
                pass

    def end_provider_inline(self, *, refresh: bool = False) -> None:
        """退出页内视图，回到供应商列表。"""
        self.show_provider_list()
        if refresh:
            bridge = self._provider_bridge()
            if bridge is not None:
                bridge._refresh_items()

    def is_provider_inline_active(self) -> bool:
        if self.__dict__.get("_active_provider_form") is not None:
            return True
        return (self.__dict__.get("_provider_view_request") or "list") != "list"

    def _provider_write_value(self, key: str, value) -> None:
        form = self.__dict__.get("_active_provider_form")
        if form is None:
            return
        try:
            form._write_value(key, value)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[ProviderPage] 写入 {key} 失败: {e}")

    def _provider_bridge(self):
        bridge = self.__dict__.get("llmProviderCard")
        return bridge if isinstance(bridge, _ProviderListBridge) else bridge

    def _scroll_provider_page_to_top(self) -> None:
        layout_map = self.__dict__.get("_page_widgets")
        page = layout_map.get("provider") if isinstance(layout_map, dict) else None
        if isinstance(page, QScrollArea):
            bar = page.verticalScrollBar()
            if bar is not None:
                bar.setValue(0)

    def _provider_schema(self, *, include_wall: bool = True) -> dict:
        from ....dependencies import provider_profiles
        from ....dependencies import provider_save_plan
        from .provider_setting_card import (
            _GROUP_COLORS,
            _GROUP_ORDER,
            _group_of,
            capability_sections_for_wall,
        )

        bridge = self._provider_bridge()
        providers = bridge._providers() if bridge is not None else {}
        default_provider = bridge._default_provider() if bridge is not None else ""

        # 同名配置后缀（#2/#3），与 Qt 版同一口径
        name_groups: dict = {}
        for cid, info in providers.items():
            name_groups.setdefault(info.get("provider_name", cid), []).append(cid)
        suffix_map: dict = {}
        for cids in name_groups.values():
            if len(cids) == 1:
                suffix_map[cids[0]] = 0
            else:
                for idx, cid in enumerate(cids):
                    suffix_map[cid] = idx

        grouped: dict = {}
        capability_rows: dict = {}
        for config_id, info in providers.items():
            cap = provider_profiles.resolve_capability_type(info)
            if cap != "chat":
                capability_rows.setdefault(cap, []).append((config_id, info))
                continue
            group = _group_of(info.get("provider_name", config_id), info)
            grouped.setdefault(group, []).append((config_id, info))

        def _item(config_id: str, info: dict) -> dict:
            provider_name = info.get("provider_name", config_id)
            display_name = info.get("name", "") or provider_name
            suffix = suffix_map.get(config_id, 0)
            if suffix >= 1:
                display_name = f"{display_name} #{suffix + 1}"
            is_default = (config_id == default_provider) or (
                provider_name == default_provider
            )
            desc = ""
            models = info.get("模型列表")
            names = [name for name in models if isinstance(name, str) and name] if isinstance(models, list) else []
            current = info.get("模型名称")
            # 旧配置可能仅有当前模型。设置页也应能搜到已关闭的模型，便于重新启用。
            enabled = provider_save_plan.filter_disabled_models(names, info)
            if isinstance(models, list):
                desc = f"{len(names)} 个模型 · {len(enabled)} 启用"
            if isinstance(current, str) and current and current not in names:
                names.append(current)
                if not provider_save_plan.is_model_disabled(current, info):
                    enabled.append(current)
            enabled_names = set(enabled)
            dot, dot_title = self._provider_dot(info)
            if isinstance(models, list) and not enabled and provider_profiles.resolve_capability_type(info) == "chat":
                desc = "尚未启用模型，点「编辑」打开模型开关" if names else "尚未添加模型，点「编辑」获取或手动添加"
                if info.get("模型刷新状态") == "ok":
                    dot, dot_title = "", ""
            return {
                "key": f"provider:{config_id}",
                "id": config_id,
                "name": display_name,
                "icon": self._provider_icon_uri(provider_name),
                "letter": self._provider_letter(provider_name),
                "color": self._provider_color(provider_name),
                "desc": desc,
                "dot": dot,
                "dot_title": dot_title,
                "default": is_default,
                "search": f"{display_name} {provider_name}",
                "search_models": [[name, name in enabled_names] for name in names],
            }

        groups = []
        for group in _GROUP_ORDER:
            rows = grouped.get(group)
            if not rows:
                continue
            groups.append(
                {
                    "key": group,
                    "label": group,
                    "color": _GROUP_COLORS.get(group, ""),
                    "items": [_item(cid, info) for cid, info in rows],
                }
            )
        # 普通列表无能力型配置时，无需为一组空标题等待插件注册完成。
        sections = capability_sections_for_wall() if capability_rows else ()
        for cap_type, label in sections:
            rows = capability_rows.get(cap_type)
            if not rows:
                continue
            groups.append(
                {
                    "key": cap_type,
                    "label": label,
                    "color": "",
                    "items": [_item(cid, info) for cid, info in rows],
                }
            )

        return {
            "sections": [
                {
                    # 页面标题已是「供应商」，区块不再重复一层标题
                    "title": "",
                    "rows": [
                        {
                            "type": "providers",
                            "key": "provider_list",
                            "groups": groups,
                            "search_placeholder": "搜索供应商 / 模型",
                            "empty": "还没有供应商，添加后即可选择模型。",
                            "add_label": "添加供应商",
                            "add_action": "provider:add",
                            "total_text": f"共 {len(providers)} 个",
                            "wall_groups": self._provider_wall_groups() if include_wall else [],
                            "catalog": self._model_catalog_payload(),
                        }
                    ],
                }
            ]
        }

    def _provider_wall_groups(self) -> list:
        """供应商墙数据：预置服务商按 OAuth / Coding Plan / 本地 / API / 能力分组。"""
        try:
            from ....dependencies import provider_catalog
            from .provider_picker_card import _provider_caption
            from .provider_setting_card import (
                _GROUP_COLORS,
                _GROUP_ORDER,
                _group_of,
                capability_sections_for_wall,
            )

            providers = provider_catalog.all()
        except Exception:  # noqa: BLE001 - 注册表未就绪仍保留自定义入口
            providers = []

        def _item(p, group_label: str) -> dict:
            name = str(getattr(p, "name", "") or "")
            api_url = str(getattr(p, "api_url", "") or "")
            family = str(getattr(p, "family", "") or "")
            return {
                "name": name,
                "raw_name": name,
                "caption": _provider_caption(api_url, family, group_label),
                "icon": self._provider_icon_uri(name),
                "letter": self._provider_letter(name) or name[:1].upper() or "?",
                "color": self._provider_color(name),
            }

        grouped: dict = {}
        capability_groups: dict = {}
        for p in providers:
            capability_type = str(getattr(p, "capability_type", "chat") or "chat")
            if capability_type != "chat":
                capability_groups.setdefault(capability_type, []).append(p)
                continue
            pseudo_info = {
                "认证方式": getattr(p, "auth_type", "") or "",
                "API_URL": getattr(p, "api_url", "") or "",
            }
            group = _group_of(str(getattr(p, "name", "") or ""), pseudo_info)
            grouped.setdefault(group, []).append(p)

        groups: list = []
        for group in _GROUP_ORDER:
            rows = grouped.get(group)
            if not rows:
                continue
            groups.append(
                {
                    "key": group,
                    "label": group,
                    "color": _GROUP_COLORS.get(group, ""),
                    "items": [_item(p, group) for p in rows],
                }
            )
        for cap_type, label in capability_sections_for_wall():
            rows = capability_groups.get(cap_type)
            if not rows:
                continue
            groups.append(
                {
                    "key": cap_type,
                    "label": label,
                    "color": "",
                    "items": [_item(p, label) for p in rows],
                }
            )
        groups.append(
            {
                "key": "custom",
                "label": "其他",
                "color": "",
                "items": [
                    {
                        "name": "自定义供应商",
                        "raw_name": "__custom__",
                        "caption": "填写 API 地址和模型名称",
                        "icon": "",
                        "letter": "+",
                        "color": "",
                        "custom": True,
                    }
                ],
            }
        )
        return groups

    def _provider_dot(self, info: dict) -> tuple:
        """状态点颜色 + 提示（无刷新状态/无刷新能力时不画）"""
        status = str(info.get("模型刷新状态", "") or "")
        if not status:
            return "", ""
        has_cap = bool(str(info.get("API_URL", "") or "").strip())
        if not has_cap:
            try:
                from ....dependencies import provider_catalog

                p = provider_catalog.get(info.get("provider_name", ""))
                if p is not None and callable((p.capabilities or {}).get("models_hook")):
                    has_cap = True
            except Exception:  # noqa: BLE001 - 注册表不可用时按无能力处理
                pass
        if not has_cap:
            return "", ""
        colors = {"ok": "#2ecc71", "auth_failed": "#e74c3c", "unreachable": "#e74c3c"}
        texts = {"ok": "可用", "auth_failed": "鉴权失败", "unreachable": "网络不通", "empty": "无模型"}
        return colors.get(status, "#95a5a6"), texts.get(status, status)

    @classmethod
    def _provider_icon_uri(cls, provider_name: str) -> str:
        """服务商图标 → PNG data URI（插件图标体系，取不到返回空走字母回退）"""
        try:
            from ....qt.config import isDarkTheme

            key = (provider_name, bool(isDarkTheme()))
        except Exception:  # noqa: BLE001
            key = (provider_name, False)
        if key in cls._PROVIDER_ICON_CACHE:
            return cls._PROVIDER_ICON_CACHE[key]
        uri = ""
        try:
            from ....utils.provider_icons import get_provider_icon

            icon = get_provider_icon(provider_name)
            if icon is not None and not icon.isNull():
                import base64

                from PyQt5.QtCore import QBuffer, QIODevice

                pix = icon.pixmap(30, 30)
                if not pix.isNull():
                    buf = QBuffer()
                    buf.open(QIODevice.WriteOnly)
                    if pix.save(buf, "PNG"):
                        uri = "data:image/png;base64," + base64.b64encode(
                            bytes(buf.data())
                        ).decode("ascii")
                    buf.close()
        except Exception:  # noqa: BLE001 - 图标失败不影响列表
            uri = ""
        cls._PROVIDER_ICON_CACHE[key] = uri
        return uri

    @staticmethod
    def _provider_letter(provider_name: str) -> str:
        letters = ""
        for part in provider_name.split():
            if not part or part in ("(", ")", "（", "）"):
                continue
            for ch in part:
                if ch.isalpha():
                    letters += ch
                    break
            if len(letters) >= 2:
                break
        return letters

    @staticmethod
    def _provider_color(provider_name: str) -> str:
        colors = ["#0078d4", "#e74c3c", "#2ecc71", "#9b59b6", "#f39c12", "#1abc9c", "#34495e"]
        hash_val = sum(ord(c) for c in provider_name)
        return colors[hash_val % len(colors)]

    def _provider_action_dispatch(self, action: str) -> None:
        if not isinstance(action, str):
            return
        if action.startswith("pe:"):
            form = self.__dict__.get("_active_provider_form")
            if form is not None:
                try:
                    form._dispatch(action)
                except Exception as e:  # noqa: BLE001
                    logger.warning(f"[ProviderPage] 处理动作 {action} 失败: {e}")
            return
        if action == "provider:refresh_catalog":
            self.refresh_model_catalog()
            return
        if action == "provider:back_list":
            self.providerInlineLeaveRequested.emit()
            return
        if action == "provider:inline_back":
            self.providerInlineBackRequested.emit()
            return
        if action == "provider:inline_save":
            form = self.__dict__.get("_active_provider_form")
            if form is not None:
                try:
                    form._on_save()
                except Exception as e:  # noqa: BLE001
                    logger.warning(f"[ProviderPage] 保存表单失败: {e}")
            return
        bridge = self._provider_bridge()
        if bridge is None:
            return
        if action == "provider:add":
            bridge._show_add_dialog()
        elif action == "provider:add_custom":
            bridge.presetPicked.emit("__custom__")
        elif action.startswith("provider:move:"):
            try:
                import json as _json

                payload = _json.loads(action[len("provider:move:"):])
            except Exception:  # noqa: BLE001
                payload = None
            move = getattr(bridge, "_move_provider_payload", None)
            if callable(move):
                move(payload)
        elif action.startswith("provider:wall_pick:"):
            bridge.presetPicked.emit(action[len("provider:wall_pick:"):])
        elif action.startswith("provider:models:"):
            try:
                target = json.loads(action.split(":", 2)[2])
            except ValueError:
                return
            if not isinstance(target, list) or len(target) != 2 or not all(isinstance(v, str) and v for v in target):
                return
            config_id, query = target
            bridge._show_edit_dialog(config_id)
            form = self.__dict__.get("_active_provider_form")
            web = self.provider_web_page()
            if web is not None and form is not None and form.provider_info.get("config_id") == config_id:
                web.call_js("__filterProviderModels", query)
                web.reveal_setting("pe:model:search")
        elif action.startswith("provider:edit:"):
            bridge._show_edit_dialog(action.split(":", 2)[2])
        elif action.startswith("provider:delete:"):
            bridge._remove_provider(action.split(":", 2)[2])
        elif action.startswith("provider:select:"):
            bridge._select_provider(action.split(":", 2)[2])

    # ── 模型目录缓存（首行状态 + 手动刷新，对齐 codefox）──────────

    @staticmethod
    def _format_catalog_time(ts) -> str:
        try:
            import time as _time

            return _time.strftime("%Y-%m-%d %H:%M", _time.localtime(float(ts))) if ts else ""
        except Exception:  # noqa: BLE001
            return ""

    def _model_catalog_payload(self) -> dict:
        count = 0
        fetched_at = None
        has_cache = False
        try:
            from ....dependencies import model_catalog

            result = model_catalog.get_dynamic_models()
            caps = getattr(result, "model_capabilities", {}) or {}
            count = len(caps)
            fetched_at = getattr(result, "fetched_at", None)
            has_cache = bool(caps or (getattr(result, "provider_models", {}) or {}))
        except Exception:  # noqa: BLE001 - 目录状态失败不影响供应商页
            pass
        busy = bool(self.__dict__.get("_catalog_busy", False))
        updated = self._format_catalog_time(fetched_at)
        if has_cache:
            parts = ["models.dev"]
            if count:
                parts.append(f"{count} 个模型")
            if updated:
                parts.append(f"更新于 {updated}")
            meta = " · ".join(parts)
        else:
            meta = "models.dev · 尚未同步模型目录"
        if busy:
            meta = "正在刷新模型缓存…" if not has_cache else (" ".join(meta.split(" · ")[:2]) + " · 正在刷新…")
        return {
            "label": "模型缓存",
            "meta": meta,
            "dot": "loading" if busy else ("ok" if has_cache else "off"),
            "busy": busy,
            "count": count,
            "updated_at": updated,
        }

    def refresh_model_catalog(self) -> None:
        """手动刷新 models.dev 模型目录缓存（后台线程，不阻塞页面）。"""
        if self.__dict__.get("_catalog_busy"):
            return
        self._catalog_busy = True
        self._catalog_refresh_seq = int(self.__dict__.get("_catalog_refresh_seq", 0)) + 1
        web = self.provider_web_page()
        if web is not None:
            try:
                web.call_js("__setProviderCatalog", self._model_catalog_payload())
            except Exception:  # noqa: BLE001
                pass
        try:
            from ....dependencies import model_catalog

            started = model_catalog.refresh_dynamic_models_async(force=True, on_done=self._on_catalog_worker_done)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[ProviderPage] 启动模型缓存刷新失败: {e}")
            self._catalog_busy = False
            self._on_model_catalog_refreshed(None)
            return
        if not started:
            # 已有刷新在途：等它结束再收尾，避免再次发网络请求
            self._wait_catalog_refresh(0)

    def _on_catalog_worker_done(self, result) -> None:
        """后台线程回调：经信号转回主线程处理。"""
        try:
            self.modelCatalogRefreshDone.emit(result)
        except RuntimeError:
            pass

    def _wait_catalog_refresh(self, attempt: int) -> None:
        if not self.__dict__.get("_catalog_busy"):
            return
        if attempt >= 40:
            self._on_model_catalog_refreshed(None)
            return
        inflight = None
        try:
            from ....dependencies import model_catalog

            inflight = model_catalog.refresh_in_progress()
        except Exception:  # noqa: BLE001
            inflight = None
        if inflight:
            QTimer.singleShot(250, lambda: self._wait_catalog_refresh(attempt + 1))
            return
        self._on_model_catalog_refreshed(None)

    def _on_model_catalog_refreshed(self, result) -> None:
        if not self.__dict__.get("_catalog_busy"):
            return
        self._catalog_busy = False
        fresh = (
            result is not None
            and getattr(result, "fetched_at", None) is not None
            and not getattr(result, "from_cache", False)
        )
        ok = fresh or (result is None and bool(self._model_catalog_payload().get("count")))
        self._refresh_provider_catalog_ui()
        form = self.__dict__.get("_active_provider_form")
        if form is not None and hasattr(form, "refresh_after_catalog_update"):
            try:
                form.refresh_after_catalog_update()
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[ProviderPage] 刷新表单模型能力失败: {e}")
        try:
            from ....qt.info_bar import InfoBar, InfoBarPosition
            from ...tab_manager_window import TabManagerWindow

            parent = TabManagerWindow.get_instance() or self.window()
            if ok:
                count = self._model_catalog_payload().get("count", 0)
                InfoBar.success(
                    "模型缓存已更新",
                    f"已同步 {count} 个模型" if count else "模型目录已同步",
                    parent=parent,
                    duration=2500,
                    position=InfoBarPosition.BOTTOM,
                )
            else:
                InfoBar.warning(
                    "模型缓存刷新失败",
                    "无法连接 models.dev，继续使用本地缓存",
                    parent=parent,
                    duration=3500,
                    position=InfoBarPosition.BOTTOM,
                )
        except Exception:  # noqa: BLE001 - 通知失败不影响刷新结果
            pass

    def _refresh_provider_catalog_ui(self) -> None:
        web = self.provider_web_page()
        if web is not None:
            try:
                web.call_js("__setProviderCatalog", self._model_catalog_payload())
            except Exception:  # noqa: BLE001
                pass
        bridge = self._provider_bridge()
        if bridge is not None:
            try:
                bridge._refresh_items()
            except Exception as e:  # noqa: BLE001
                logger.debug(f"[ProviderPage] 刷新供应商列表失败: {e}")

    # ── 懒构造分页（首次进页/空闲帧预热时才构建，见 _ensure_page_ready）───

    # 同一份映射负责页面回显、写入和其他窗口修改后的同步。
    _COMMON_ITEMS = {
        "lock_screen_remote": "lock_screen_remote_enabled",
        "auto_start": "auto_start",
        "single_instance": "enable_single_instance",
        "message_identity": "ui_message_identity",
        "visual_preference": "llm_visual_preference",
        "qt_renderer": "qt_message_renderer",
        "agent_runtime": "llm_agent_runtime",
        "busy_enter": "busy_enter_behavior",
        "notify_enabled": "llm_notify_enabled",
        "notify_skip_focused": "llm_notify_skip_focused",
        "notify_sound": "llm_notify_sound",
        "crash_notify": "crash_notify_on_startup",
        "session_auto_archive_days": "session_auto_archive_days",
    }

    def _runtime_options(self):
        from ....dependencies import agent_runtimes

        options = agent_runtimes.runtime_options()
        saved = self.cfg.llm_agent_runtime.value
        if saved and saved not in {item["value"] for item in options}:
            options.append({"value": saved, "label": "运行时不可用 · 暂用内置"})
        return options

    def _build_common_page(self):
        """通用设置页：项目目录 / 启动 / 消息输入 / 通知（Servo 渲染）"""
        import os
        from functools import partial

        from ....utils.notification_sounds import NOTIFICATION_SOUNDS
        from .web_settings_page import SettingsWebPage

        windows = sys.platform == "win32"
        isolated = bool(os.environ.get("DRIFOX_DATA_DIR"))
        common_layout = self._page_layouts["common"]
        common_layout.setContentsMargins(0, 4, 6, 4)
        common_layout.setSpacing(0)
        # 分区标题改由 HTML 渲染，这里保留空列表兼容 refresh_style 的遍历
        self._common_sections = []

        self._agent_runtime_options = self._runtime_options()
        self.commonWebSection = SettingsWebPage(
            {
                "sections": [
                    {
                        "title": "项目与工作区",
                        "rows": [
                            {
                                "type": "path",
                                "key": "workspaces_dir",
                                "title": "默认项目目录",
                                "desc": (
                                    "当前实例由 DRIFOX_DATA_DIR 指定工作区，无法在这里更改"
                                    if isolated else "仅影响之后新建且未绑定根目录的项目"
                                ),
                                "buttons": [] if isolated else [
                                    {"label": "更改", "action": "pick_workspaces_dir"},
                                    {"label": "恢复默认", "action": "reset_workspaces_dir"},
                                ],
                            }
                        ],
                    },
                    {
                        "title": "启动与运行",
                        "rows": [
                            {
                                "type": "switch",
                                "key": "lock_screen_remote",
                                "title": "锁屏远程",
                                "desc": "运行期间保持系统唤醒、屏幕常亮" if windows else "保持系统唤醒和屏幕常亮，仅支持 Windows",
                                "disabled": not windows,
                            },
                            {
                                "type": "switch",
                                "key": "auto_start",
                                "title": "开机自启",
                                "desc": "系统启动时自动运行 DriFox" if windows else "当前仅支持 Windows",
                                "disabled": not windows,
                            },
                            {
                                "type": "switch",
                                "key": "single_instance",
                                "title": "单实例限制",
                                "desc": "开启后只允许一个 DriFox 实例，重启生效",
                            },
                        ],
                    },
                    {
                        "title": "消息与输入",
                        "rows": [
                            {
                                "type": "select",
                                "key": "agent_runtime",
                                "title": "主智能体运行时",
                                "desc": "从下一条消息生效。可在模型参数中为当前会话单独选择",
                                "options": self._agent_runtime_options,
                            },
                            {
                                "type": "switch",
                                "key": "message_identity",
                                "title": "消息身份行",
                                "desc": "每条消息显示发送者头像与名称",
                            },
                            {
                                "type": "switch",
                                "key": "visual_preference",
                                "title": "可视化倾向",
                                "desc": "主动用图片和录屏展示进度与成果。关闭后优先使用文字，仍可按需展示",
                            },
                            {
                                "type": "switch",
                                "key": "qt_renderer",
                                "title": "纯 Qt 消息渲染（实验）",
                                "desc": "新加载的助手消息改用原生控件渲染，已显示的消息保持原样",
                            },
                            {
                                "type": "select",
                                "key": "busy_enter",
                                "title": "繁忙时 Enter 键行为",
                                "desc": "回复中按 Enter 可插话或排队，Ctrl+Enter 使用另一种方式。按 Shift+Enter 换行。",
                                "options": [
                                    {"value": "interject", "label": "插话发送"},
                                    {"value": "queue", "label": "排队发送"},
                                ],
                            },
                        ],
                    },
                    {
                        "title": "系统通知",
                        "rows": [
                            {
                                "type": "switch",
                                "key": "notify_enabled",
                                "title": "智能体完成通知",
                                "desc": "回复完成、需要回答问题或授权时发送系统通知",
                            },
                            {
                                "type": "switch",
                                "key": "notify_skip_focused",
                                "title": "窗口在焦点时不通知",
                                "desc": "开启后仅在窗口位于后台、隐藏或最小化时提醒",
                            },
                            {
                                "type": "select",
                                "key": "notify_sound",
                                "title": "通知提示音",
                                "desc": "选择“无”时只显示通知",
                                "options": [
                                    {"value": key, "label": label} for key, label in NOTIFICATION_SOUNDS.items()
                                ],
                                "button": {"label": "试听", "action": "preview_notify_sound", "disabledValue": "none"},
                            },
                            {
                                "type": "switch",
                                "key": "crash_notify",
                                "title": "崩溃通知",
                                "desc": "启动时提示上次崩溃，独立于智能体通知",
                            },
                        ],
                    },
                    {
                        "title": "会话与归档",
                        "rows": [
                            {
                                "type": "select",
                                "key": "session_auto_archive_days",
                                "title": "闲置会话自动归档",
                                "desc": "超过所选天数没有新消息的会话将移至归档，可在归档页恢复",
                                "options": [
                                    {"value": "off", "label": "关闭"},
                                    {"value": "7", "label": "7 天"},
                                    {"value": "14", "label": "14 天"},
                                    {"value": "30", "label": "30 天"},
                                ],
                            },
                        ],
                    },
                ]
            },
            values_provider=self._common_values,
            writers={key: partial(self._write_common_value, key) for key in self._COMMON_ITEMS},
            actions={
                "preview_notify_sound": self._preview_notify_sound,
                "pick_workspaces_dir": self._pick_workspaces_dir,
                "reset_workspaces_dir": self._reset_workspaces_dir,
            },
            parent=self,
        )
        common_layout.addWidget(self.commonWebSection)
        common_layout.addStretch(1)
        from ....dispatch import watch_setting

        for attr in (*self._COMMON_ITEMS.values(), "default_workspaces_dir"):
            watch_setting(getattr(self.cfg, attr), self._refresh_common_values)

    def _refresh_common_values(self, item):
        # 只推送变更字段，避免旧快照覆盖 Web 页上快速连点的其他开关。
        for key, attr in self._COMMON_ITEMS.items():
            if item is getattr(self.cfg, attr):
                unsupported = sys.platform != "win32" and key in ("auto_start", "lock_screen_remote")
                self._sync_common_value(key, False if unsupported else item.value)
                return
        self._sync_common_value("workspaces_dir", self._common_values()["workspaces_dir"])

    def _preview_notify_sound(self):
        from ....utils.notification_sounds import play_notification_sound

        play_notification_sound(self.cfg.llm_notify_sound.value)

    def _common_values(self) -> dict:
        """通用页的配置快照"""
        from ....dependencies import base_paths

        override = str(self.cfg.default_workspaces_dir.value or "").strip()
        values = {key: getattr(self.cfg, attr).value for key, attr in self._COMMON_ITEMS.items()}
        values["workspaces_dir"] = str(base_paths.get_default_workspaces_dir(override))
        if sys.platform != "win32":
            values.update(lock_screen_remote=False, auto_start=False)
        return values

    def _write_common_value(self, key: str, raw: str) -> None:
        """系统操作成功后才持久化。取消、无效值和保存失败都用实际值纠正页面。"""
        item = getattr(self.cfg, self._COMMON_ITEMS[key])
        old = item.value
        value = {"true": True, "false": False}.get(raw) if isinstance(old, bool) else raw
        if key == "agent_runtime":
            from ....dependencies import agent_runtimes

            if value not in {item["value"] for item in agent_runtimes.runtime_options()}:
                self._sync_common_value(key, old)
                return
        if not item.validator.validate(value) or (
            sys.platform != "win32" and key in ("auto_start", "lock_screen_remote")
        ):
            self._sync_common_value(key, self._common_values()[key])
            return
        if old == value:
            return

        try:
            if key == "auto_start":
                self._on_toggled(value)
            elif key == "lock_screen_remote":
                self._on_lock_remote_toggled(value)
            self.cfg.set(item, value, save=True)
        except startup_manager.AutoStartCancelled:
            self._sync_common_value(key, old)
            return
        except Exception as exc:
            from ....qt.info_bar import InfoBar, InfoBarPosition

            # 系统开关已执行成功时，显示本机的实际状态，下次启动再校准。
            if key not in ("auto_start", "lock_screen_remote"):
                item.value = old
            self._sync_common_value(key, item.value)
            logger.warning(f"[LLMSettingsCard] 更新 {key} 失败: {exc}")
            InfoBar.error(
                title="设置失败", content=str(exc), position=InfoBarPosition.BOTTOM, duration=3500, parent=self.window()
            )
            return

        if key == "session_auto_archive_days":
            from ....main_widget import OpenAIChatToolWindow

            OpenAIChatToolWindow.trigger_auto_archive_check()
        elif key == "visual_preference":
            # 既有对话会复用主助手提示，切换后下次构建请求时重新读取偏好。
            from drifox_zero.sdk import caps_for

            invalidate = caps_for("session.invalidate", surface="ui")
            if callable(invalidate):
                invalidate()
        elif key == "notify_sound" and value == "none":
            self._preview_notify_sound()  # 取消仍在加载或播放的试听

    def _sync_common_value(self, key: str, value) -> None:
        """把权威值推回 Web 页（副作用回滚配置时用）"""
        section = getattr(self, "commonWebSection", None)
        if section is not None:
            section.push_value(key, value)

    def _pick_workspaces_dir(self) -> None:
        """选择默认项目目录"""
        import os
        from pathlib import Path

        from PyQt5.QtWidgets import QFileDialog

        from ....dependencies import base_paths

        if os.environ.get("DRIFOX_DATA_DIR"):
            return
        override = str(self.cfg.default_workspaces_dir.value or "").strip()
        start = str(base_paths.get_default_workspaces_dir(override))
        if not os.path.isdir(start):
            start = str(Path.home())
        folder = QFileDialog.getExistingDirectory(
            self.window(),
            "选择默认项目目录",
            start,
            QFileDialog.ShowDirsOnly | QFileDialog.DontResolveSymlinks,
        )
        if not folder:
            return
        self._save_workspaces_dir(folder)

    def _reset_workspaces_dir(self) -> None:
        self._save_workspaces_dir("")

    def _save_workspaces_dir(self, folder: str) -> None:
        import os

        from ....qt.info_bar import InfoBar, InfoBarPosition

        if os.environ.get("DRIFOX_DATA_DIR"):
            return
        item = self.cfg.default_workspaces_dir
        old = item.value
        try:
            self.cfg.set(item, folder, save=True)
        except Exception as exc:
            item.value = old
            InfoBar.error(
                title="保存失败", content=f"无法保存默认项目目录: {exc}",
                position=InfoBarPosition.BOTTOM, duration=4000, parent=self.window(),
            )
            return
        InfoBar.success(
            title="已更新默认项目目录" if folder else "已恢复默认项目目录",
            content="之后自动创建的项目文件夹将放在此目录下",
            position=InfoBarPosition.BOTTOM, duration=3000, parent=self.window(),
        )

    def _build_render_page(self):
        """渲染与性能页：待生效提示 / 当前生效参数 / 后端与共享上下文"""
        from .web_settings_page import SettingsWebPage

        if getattr(self, "renderWebSection", None) is not None:
            return
        render_layout = self._page_layouts["render"]
        render_layout.setContentsMargins(0, 4, 6, 4)
        render_layout.setSpacing(0)

        self._render_items = [self.cfg.render_share_gl_contexts]
        if sys.platform == "win32":
            self._render_items.append(self.cfg.render_backend)
        self._render_baseline = [item.value for item in self._render_items]

        self.renderWebSection = SettingsWebPage(
            self._render_schema(),
            values_provider=self._render_values,
            writers=self._render_writers(),
            actions=self._render_actions(),
            parent=self,
        )
        render_layout.addWidget(self.renderWebSection)
        render_layout.addStretch(1)

        for item in self._render_items:
            item.valueChanged.connect(self._refresh_render_pending)

    def _render_pending_count(self) -> int:
        return sum(
            1
            for item, base in zip(self._render_items, self._render_baseline)
            if item.value != base
        )

    def _render_schema(self) -> dict:
        win = sys.platform == "win32"
        pending = self._render_pending_count()
        rows = [
            {
                "type": "badge",
                "key": "render_state",
                "label": "待生效变更",
                "text": f"{pending} 项待生效" if pending else "已是最新",
                "tone": "warn" if pending else "ok",
            },
            {
                "type": "button",
                "action": "restart_app",
                "title": "手动重启",
                "desc": "本页所有变更需重启应用后生效",
                "label": "立即重启",
            },
            {
                "type": "status",
                "key": "render_summary",
                "text": "",
            },
            {
                "type": "status",
                "key": "render_options",
                "hideWhenEmpty": True,
                "text": "",
                "mono": True,
            },
            {
                "type": "button",
                "action": "copy_render",
                "title": "完整参数",
                "desc": "复制当前生效的渲染参数到剪贴板",
                "label": "复制",
            },
            {
                "type": "button",
                "action": "reset_render",
                "title": "恢复默认",
                "desc": "把本页配置恢复为默认值，重启后生效",
                "label": "恢复默认",
            },
        ]
        if win:
            rows.append(
                {
                    "type": "select",
                    "key": "render_backend",
                    "title": "Windows 图形后端",
                    "desc": "桌面界面与网页内核使用的图形驱动，重启后生效",
                    "options": [
                        {"value": "auto", "label": "自动"},
                        {"value": "hardware", "label": "硬件 (D3D11)"},
                        {"value": "software", "label": "软件 (WARP)"},
                        {"value": "software_gl", "label": "软件 OpenGL"},
                        {"value": "vulkan", "label": "Vulkan"},
                        {"value": "d3d9", "label": "D3D9"},
                    ],
                }
            )
        rows.append(
            {
                "type": "switch",
                "key": "share_gl",
                "title": "共享 Qt 图形上下文",
                "desc": "允许桌面界面的 OpenGL 控件共享资源，重启后生效",
            }
        )
        return {"sections": [{"title": "", "desc": "网页内核与桌面图形后端；改动需重启生效", "rows": rows}]}

    def _render_values(self) -> dict:
        from ....utils.render_env import describe_applied

        try:
            applied = describe_applied()
        except Exception as e:  # noqa: BLE001 - 取不到就留空，不影响其它设置
            logger.warning(f"[LLMSettingsCard] 读取渲染环境失败: {e}")
            applied = {}
        backend_text = {
            "hardware": "硬件 D3D11",
            "software": "软件 WARP",
            "software_gl": "软件 GL",
            "vulkan": "Vulkan",
            "d3d9": "D3D9",
            "custom": "外部覆盖",
            "": "系统默认",
        }.get(applied.get("backend", ""), applied.get("backend") or "系统默认")
        detail_lines = ["默认网页内核：Servo"]
        if applied.get("servo_graphics"):
            detail_lines.append(f"DRIFOX_SERVO_GRAPHICS={applied['servo_graphics']}")
        if applied.get("opengl"):
            detail_lines.append(f"QT_OPENGL={applied['opengl']}")
        if applied.get("angle"):
            detail_lines.append(f"QT_ANGLE_PLATFORM={applied['angle']}")
        return {
            "render_summary": f"默认网页内核 Servo · Qt 桌面图形 {backend_text}",
            "render_detail": "\n".join(detail_lines),
            "render_options": "\n".join(detail_lines[1:]),
            "render_backend": str(self.cfg.render_backend.value or "auto"),
            "share_gl": bool(self.cfg.render_share_gl_contexts.value),
        }

    def _render_writers(self) -> dict:
        return {
            "render_backend": lambda v: self._write_appearance_option(self.cfg.render_backend, v),
            "share_gl": lambda v: self._write_render_bool(
                self.cfg.render_share_gl_contexts, v
            ),
        }

    def _render_actions(self) -> dict:
        return {
            "restart_app": self._restart_app,
            "copy_render": self._copy_render_detail,
            "reset_render": self._reset_render_defaults,
        }

    def _write_render_bool(self, item, raw: str) -> None:
        """布尔配置写入：OptionsSettingCard 那套字符串比较对 bool 不成立"""
        value = str(raw).lower() == "true"
        if bool(item.value) != value:
            self.cfg.set(item, value, save=True)

    def _refresh_render_pending(self, *_args) -> None:
        """任一渲染配置变更 → 刷新待生效徽章"""
        section = getattr(self, "renderWebSection", None)
        if section is None:
            return
        pending = self._render_pending_count()
        if pending:
            section.set_badge("render_state", f"{pending} 项待生效", "warn")
        else:
            section.set_badge("render_state", "已是最新", "ok")

    def _restart_app(self) -> None:
        from ....utils import app_restart as restart

        restart.restart_application()

    def _render_feedback(self, message: str) -> None:
        """提示借用标题右边的空白，不会盖住网页按钮或改变页面高度。"""
        if not hasattr(self, "_render_status"):
            self._render_status = QLabel(self._page_title)
            self._render_status.setAttribute(Qt.WA_TransparentForMouseEvents)
            self._render_timer = QTimer(self._render_status)
            self._render_timer.setSingleShot(True)
            self._render_timer.timeout.connect(self._render_status.hide)
        title = self._page_title
        status = self._render_status
        status.setStyleSheet(f"background: transparent; color: {Colors.TEXT_SECONDARY}; {font_size_css(13)}")
        status.setText(message)
        status.adjustSize()
        status.move(title.fontMetrics().horizontalAdvance(title.text()) + 16, (title.height() - status.height()) // 2)
        status.show()
        self._render_timer.start(2500)

    def _copy_render_detail(self) -> None:
        from PyQt5.QtWidgets import QApplication

        QApplication.clipboard().setText(str(self._render_values().get("render_detail") or ""))
        self._render_feedback("参数已复制")

    def _reset_render_defaults(self) -> None:
        for item in self._render_items:
            self.cfg.set(item, item.defaultValue, save=True)
        self._refresh_render_pending()
        self._render_feedback("已恢复默认，重启后生效")

    def _build_security_page(self):
        """安全中心页：状态概览 + 执行限制 + 审批规则 + 备份恢复（Servo 渲染）"""
        from .web_settings_page import SettingsWebPage

        if getattr(self, "securityWebSection", None) is not None:
            return
        security_layout = self._page_layouts["security"]
        security_layout.setContentsMargins(0, 4, 6, 4)
        security_layout.setSpacing(0)

        self.securityWebSection = SettingsWebPage(
            self._security_schema(),
            values_provider=self._security_values,
            writers=self._security_writers(),
            actions=self._security_actions(),
            parent=self,
        )
        security_layout.addWidget(self.securityWebSection)
        security_layout.addStretch(1)

    # ── 安全中心 ──────────────────────────────────────────

    @staticmethod
    def _sandbox_cfg():
        from ....dependencies import sandbox_config

        return sandbox_config()

    def _security_schema(self) -> dict:
        cfg = self._sandbox_cfg()
        win = sys.platform == "win32"

        # 执行限制：权限模式 + 资源配额
        exec_rows: list = []
        if win:
            exec_rows.append(
                {
                    "type": "select",
                    "key": "windows_file_access",
                    "title": "内置文件工具",
                    "desc": "控制新建和编辑文件的范围；终端命令在「审批规则」里单独设置",
                    "options": [
                        {"value": "read-only", "label": "只读"},
                        {"value": "write", "label": "仅工作区可写"},
                        {"value": "off", "label": "当前用户权限"},
                    ],
                }
            )
        else:
            modes = [
                {"value": "read-only", "label": "只读"},
                {"value": "write", "label": "可写"},
            ]
            if sys.platform == "darwin" or cfg.get("os_sandbox.level") == "write+net":
                modes.append({"value": "write+net", "label": "可写禁网"})
            modes.append({"value": "off", "label": "完全权限"})
            exec_rows.append(
                {
                    "type": "segmented",
                    "key": "os_level",
                    "title": "文件访问权限",
                    "desc": "作用于内置终端、后台命令和文件编辑；插件与外部 MCP 工具各有执行环境",
                    "options": modes,
                }
            )
        if win:
            exec_rows.extend(
                [
                    {
                        "type": "number",
                        "key": "job_memory_mb",
                        "title": "单进程内存上限",
                        "desc": "0 = 不限；按单个进程计，不是进程树总和",
                        "min": 0,
                        "max": 65536,
                        "step": 256,
                        "unit": "MB",
                    },
                    {
                        "type": "number",
                        "key": "job_active_process",
                        "title": "进程数上限",
                        "desc": "0 = 不限",
                        "min": 0,
                        "max": 1024,
                        "step": 8,
                        "unit": "个",
                    },
                    {
                        "type": "number",
                        "key": "job_cpu_time_ms",
                        "title": "进程树 CPU 时间上限",
                        "desc": "0 = 不限",
                        "min": 0,
                        "max": 3600000,
                        "step": 1000,
                        "unit": "毫秒",
                    },
                ]
            )

        # 审批策略置顶：这几项是用户最常改的，不该埋在名单下面
        approval_rows = [
            {
                "type": "select",
                "key": "approval_mode",
                "title": "处理方法",
                "desc": "触发审批时由谁裁决",
                "options": [
                    {"value": "manual", "label": "人工审批"},
                    {"value": "ai", "label": "AI 审批"},
                ],
            },
            {
                "type": "select",
                "key": "approval_model",
                "title": "审核模型",
                "desc": "AI 审批与超时 AI 审核使用的模型",
                "options": self._approval_model_options(),
            },
            {
                "type": "select",
                "key": "approval_action",
                "title": "超时处理",
                "desc": "超过等待时间后的默认动作",
                "options": [
                    {"value": "deny", "label": "拒绝"},
                    {"value": "allow", "label": "放行"},
                    {"value": "ai", "label": "交给 AI 审核"},
                ],
            },
            {
                "type": "number",
                "key": "approval_timeout",
                "title": "超时时间",
                "desc": "等待审批的最长秒数",
                "min": 5,
                "max": 3600,
                "step": 5,
                "unit": "秒",
            },
        ]

        check_rows = [
            {
                "type": "switch",
                "key": "sandbox_enabled",
                "title": "工具执行前检查",
                "desc": "检查文件路径、命令、删除和网络请求；开启后下方规则才生效",
            },
            {
                "type": "switch",
                "key": "delete_protection",
                "title": "删除保护",
                "desc": "删除前检查目标路径与豁免名单",
            },
            {
                "type": "switch",
                "key": "network_enabled",
                "title": "网络外传检测",
                "desc": "联网命令带 URL 或上传参数时审批",
            },
            {
                "type": "switch",
                "key": "sys_tools_bypass",
                "title": "系统级工具豁免",
                "desc": "wsl / wmic / sc / reg 等命令绕过审批，含其删除类操作",
            },
        ]

        list_rows = [
            {
                "type": "entries",
                "key": "path_whitelist",
                "title": "写入白名单",
                "desc": "放行工作区之外的写入",
                "placeholder": "如 D:\\other_proj 或 %USERPROFILE%\\docs",
                "empty": "暂无白名单路径",
            },
            {
                "type": "entries",
                "key": "path_blacklist",
                "title": "文件黑名单",
                "desc": "这些路径的读写一律拦截",
                "placeholder": "输入路径后回车添加",
                "empty": "暂无黑名单路径",
            },
            {
                "type": "entries",
                "key": "allow_prefixes",
                "title": "命令允许前缀",
                "desc": "以这些前缀开头的命令直接放行",
                "placeholder": "如 git status",
                "empty": "暂无允许前缀",
            },
            {
                "type": "entries",
                "key": "confirm_prefixes",
                "title": "命令确认前缀",
                "desc": "以这些前缀开头的命令需要确认",
                "placeholder": "如 rm -rf",
                "empty": "暂无确认前缀",
            },
            {
                "type": "entries",
                "key": "blacklist_domains",
                "title": "网络域名黑名单",
                "desc": "命中这些域名的联网请求一律拦截",
                "placeholder": "如 example.com",
                "empty": "暂无黑名单域名",
            },
        ]

        recovery_rows = [
            {
                "type": "switch",
                "key": "trash_enabled",
                "title": "删除前移入垃圾桶",
                "desc": "运行删除命令前，将可识别的目标移入垃圾桶",
            },
            {
                "type": "entries",
                "key": "delete_exempt",
                "title": "删除豁免路径",
                "desc": "这些目录内的删除不再弹审批，也不进垃圾桶",
                "placeholder": "如 tests/ 或 D:/other_proj/logs",
                "empty": "暂无豁免路径",
            },
            {
                "type": "button",
                "action": "open_backup_dir",
                "title": "原文件备份",
                "desc": "每次改文件前自动留一份原文件",
                "label": "打开目录",
            },
            {
                "type": "number",
                "key": "backup_limit_mb",
                "title": "备份容量上限",
                "desc": "0 = 不限，不自动清理",
                "min": 0,
                "max": 102400,
                "step": 500,
                "unit": "MB",
            },
            {
                "type": "button",
                "action": "clean_backups",
                "title": "清理备份文件",
                "desc": "按容量上限清理编辑类备份",
                "label": "立即清理",
            },
            {
                "type": "button",
                "action": "open_snapshot_dir",
                "title": "删除类备份（垃圾箱）",
                "desc": "AI 删除文件前自动移入或快照到此目录",
                "label": "打开目录",
            },
            {
                "type": "button",
                "action": "clear_snapshots",
                "title": "清空快照",
                "desc": "清空后不可找回，会二次确认",
                "label": "清空快照",
                "danger": True,
            },
        ]

        enabled = bool(cfg.get("sandbox_enabled"))
        return {
            "sections": [
                {
                    "title": "",
                    "rows": [
                        {
                            "type": "badge",
                            "key": "sandbox_state",
                            "label": "执行前检查（关闭时下方检查项仅保留配置）",
                            "text": "已开启" if enabled else "已关闭",
                            "tone": "ok" if enabled else "off",
                        }
                    ],
                },
                {"title": "审批策略", "rows": approval_rows},
                {"title": "检查项", "rows": check_rows},
                {"title": "执行限制", "rows": exec_rows},
                {
                    "title": "名单规则",
                    "rows": list_rows,
                    "collapsed": True,
                    "count": self._security_list_count(),
                },
                {"title": "备份与恢复", "rows": recovery_rows},
            ]
        }

    def _security_list_count(self) -> int:
        """名单类规则的总条目数（折叠标题右侧显示）"""
        cfg = self._sandbox_cfg()
        total = 0
        for dotted in (
            "path.whitelist",
            "path.blacklist",
            "command.allow_prefixes",
            "command.confirm_prefixes",
            "network.blacklist_domains",
        ):
            total += len(cfg.get(dotted) or [])
        return total

    def _approval_model_options(self) -> list:
        """审核模型下拉：服务商 × 模型扁平化"""
        try:
            from .security_center_card import SecurityCenterCard

            tree = SecurityCenterCard._load_approval_model_tree()
        except Exception as e:  # noqa: BLE001 - 拿不到就只留「跟随主模型」
            logger.warning(f"[LLMSettingsCard] 审核模型列表读取失败: {e}")
            tree = []
        options = [{"value": "", "label": "跟随主模型"}]
        for provider, models in tree:
            for model, _is_default in models:
                options.append(
                    {"value": f"{provider}|{model}", "label": f"{provider} · {model}"}
                )
        return options

    def _security_values(self) -> dict:
        cfg = self._sandbox_cfg()

        def entries(dotted: str) -> list:
            return list(cfg.get(dotted) or [])

        approval = cfg.get("approval") or {}
        return {
            "windows_file_access": str(cfg.get("windows_file_access") or "off"),
            "os_level": str(cfg.get("os_sandbox.level") or "off")
            if cfg.get("os_sandbox.enabled")
            else "off",
            "job_memory_mb": int(cfg.get("job_limits.memory_mb") or 0),
            "job_active_process": int(cfg.get("job_limits.active_process") or 0),
            "job_cpu_time_ms": int(cfg.get("job_limits.cpu_time_ms") or 0),
            "sandbox_enabled": bool(cfg.get("sandbox_enabled")),
            "path_whitelist": entries("path.whitelist"),
            "path_blacklist": entries("path.blacklist"),
            "allow_prefixes": entries("command.allow_prefixes"),
            "confirm_prefixes": entries("command.confirm_prefixes"),
            "delete_protection": bool(cfg.get("delete_protection")),
            "network_enabled": bool(cfg.get("network.enabled")),
            "blacklist_domains": entries("network.blacklist_domains"),
            "sys_tools_bypass": bool(cfg.get("sys_tools_bypass")),
            "approval_mode": str(approval.get("mode") or "manual"),
            "approval_model": str(approval.get("ai_model") or ""),
            "approval_timeout": int(approval.get("timeout_sec") or 60),
            "approval_action": str(approval.get("timeout_action") or "deny"),
            "trash_enabled": bool(cfg.get("delete.trash_enabled")),
            "delete_exempt": entries("delete.exempt_paths"),
            "backup_limit_mb": int(cfg.get("backup_limit_mb") or 0),
        }

    def _security_writers(self) -> dict:
        cfg = self._sandbox_cfg()

        def entry_writer(dotted: str):
            def _write(raw: str) -> None:
                try:
                    values = json.loads(raw)
                except ValueError:
                    return
                if not isinstance(values, list):
                    return
                cfg.set(dotted, [str(v) for v in values])
                cfg.save()

            return _write

        def bool_writer(dotted: str, on_change=None):
            def _write(raw: str) -> None:
                value = str(raw).lower() == "true"
                if bool(cfg.get(dotted)) != value:
                    cfg.set(dotted, value)
                    cfg.save()
                if on_change is not None:
                    on_change(value)

            return _write

        def int_writer(dotted: str):
            def _write(raw: str) -> None:
                try:
                    value = int(float(raw))
                except (TypeError, ValueError):
                    return
                if int(cfg.get(dotted) or 0) != value:
                    cfg.set(dotted, value)
                    cfg.save()

            return _write

        def approval_writer(field: str, cast=str):
            def _write(raw: str) -> None:
                payload = dict(cfg.get("approval") or {})
                payload[field] = cast(raw)
                cfg.set("approval", payload)
                cfg.save()

            return _write

        def str_writer(dotted: str):
            def _write(raw: str) -> None:
                if str(cfg.get(dotted) or "") == str(raw):
                    return
                cfg.set(dotted, str(raw))
                cfg.save()

            return _write

        return {
            "windows_file_access": str_writer("windows_file_access"),
            "os_level": self._write_os_level,
            "job_memory_mb": int_writer("job_limits.memory_mb"),
            "job_active_process": int_writer("job_limits.active_process"),
            "job_cpu_time_ms": int_writer("job_limits.cpu_time_ms"),
            "sandbox_enabled": bool_writer("sandbox_enabled", self._on_sandbox_switch),
            "path_whitelist": entry_writer("path.whitelist"),
            "path_blacklist": entry_writer("path.blacklist"),
            "allow_prefixes": entry_writer("command.allow_prefixes"),
            "confirm_prefixes": entry_writer("command.confirm_prefixes"),
            "delete_protection": bool_writer("delete_protection"),
            "network_enabled": bool_writer("network.enabled"),
            "blacklist_domains": entry_writer("network.blacklist_domains"),
            "sys_tools_bypass": bool_writer("sys_tools_bypass"),
            "approval_mode": approval_writer("mode"),
            "approval_model": approval_writer("ai_model"),
            "approval_timeout": approval_writer("timeout_sec", int),
            "approval_action": approval_writer("timeout_action"),
            "trash_enabled": bool_writer("delete.trash_enabled"),
            "delete_exempt": entry_writer("delete.exempt_paths"),
            "backup_limit_mb": int_writer("backup_limit_mb"),
        }

    def _security_actions(self) -> dict:
        return {
            "open_backup_dir": self._open_backup_dir,
            "clean_backups": self._clean_backups,
            "open_snapshot_dir": self._open_snapshot_dir,
            "clear_snapshots": self._clear_snapshots,
        }

    def _write_os_level(self, raw: str) -> None:
        cfg = self._sandbox_cfg()
        mode = str(raw)
        if mode != "off":
            cfg.set("os_sandbox.level", mode)
        cfg.set("os_sandbox.enabled", mode != "off")
        cfg.save()

    def _on_sandbox_switch(self, enabled: bool) -> None:
        """沙箱总开关：联动徽章，关闭时同步关掉依赖它的子项"""
        section = getattr(self, "securityWebSection", None)
        if section is not None:
            section.set_badge(
                "sandbox_state", "已开启" if enabled else "已关闭", "ok" if enabled else "off"
            )
        if enabled:
            return
        cfg = self._sandbox_cfg()
        for dotted in ("network.enabled", "delete_protection"):
            if cfg.get(dotted):
                cfg.set(dotted, False)
        cfg.save()

    @staticmethod
    def _open_in_explorer(path) -> None:
        """在系统文件管理器中打开目录（三平台都要覆盖，缺分支会静默无反应）"""
        import subprocess

        path.mkdir(parents=True, exist_ok=True)
        try:
            if sys.platform == "win32":
                subprocess.Popen(["explorer", str(path)])
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(path)])
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except Exception as e:  # noqa: BLE001 - 打开失败不该崩设置页
            logger.warning(f"[LLMSettingsCard] 打开目录失败: {path} ({e})")

    def _open_backup_dir(self) -> None:
        from ....dependencies import base_paths

        self._open_in_explorer(base_paths.get_app_data_dir() / "backups" / "edits")

    def _clean_backups(self) -> None:
        from .backup_cleanup import start_cleanup

        start_cleanup(self, int(self._sandbox_cfg().get("backup_limit_mb") or 0))

    def _open_snapshot_dir(self) -> None:
        from ....dependencies import base_paths

        self._open_in_explorer(base_paths.get_app_data_dir() / "backups" / "deletes")

    def _clear_snapshots(self) -> None:
        """清空删除类备份：破坏性操作，二次确认后才删

        不在这里 rglob 统计数量：2026-10-25 有过主线程遍历大目录把设置面板
        冻死的先例，确认文案就不带具体条数了。
        """
        import shutil

        from ....dependencies import base_paths
        from ...common_dialogs import ConfirmDialog

        target = base_paths.get_app_data_dir() / "backups" / "deletes"
        if not target.exists():
            return
        try:
            dialog = ConfirmDialog(
                title="清空删除类备份",
                content="将永久删除全部删除类备份，清空后无法找回。确认继续？",
                parent=self.window(),
            )
            if not dialog.exec_():
                return
        except Exception as e:  # noqa: BLE001 - 对话框不可用时保守放弃
            logger.warning(f"[LLMSettingsCard] 快照清空确认框不可用，已放弃: {e}")
            return
        try:
            shutil.rmtree(target, ignore_errors=True)
            logger.info("[LLMSettingsCard] 已清空删除类备份")
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[LLMSettingsCard] 清空快照失败: {e}")

    def _build_appearance_page(self):
        """外观样式页：模式 / 主题 / 排版 / 动效 / 主题音乐，全部 Servo 渲染"""
        from .web_settings_page import SettingsWebPage

        if getattr(self, "appearanceWebSection", None) is not None:
            return
        appearance_layout = self._page_layouts["appearance"]
        appearance_layout.setContentsMargins(0, 4, 6, 4)
        appearance_layout.setSpacing(0)

        self.appearanceWebSection = SettingsWebPage(
            self._appearance_schema(),
            values_provider=self._appearance_values,
            writers=self._appearance_writers(),
            parent=self,
        )
        self._theme_previews = _ThemePreviews(self.appearanceWebSection)
        self._theme_previews.replace(self._pending_previews)
        appearance_layout.addWidget(self.appearanceWebSection)
        appearance_layout.addStretch(1)

        # 播放态：曲目切换时更新「播放中」文案（不写配置，不进 schema）
        player = self._music_player()
        if player is not None:
            try:
                player.trackChanged.connect(self._on_music_track_changed)
            except Exception as e:  # noqa: BLE001 - 播放器不可用不影响设置页
                logger.warning(f"[LLMSettingsCard] 主题音乐信号连接失败: {e}")

    def _appearance_schema(self) -> dict:
        """外观页完整 schema（主题与曲目随当前主题变化，构建期生成）"""
        from ....startup_animation import animation_options

        self._animation_options = animation_options()
        sections = [
            {
                "title": "界面",
                "rows": [
                    {
                        "type": "segmented",
                        "key": "theme_mode",
                        "title": "外观模式",
                        "desc": "跟随系统，或固定深 / 浅",
                        "options": [
                            {"value": "auto", "label": "自动"},
                            {"value": "dark", "label": "深色"},
                            {"value": "light", "label": "浅色"},
                        ],
                    }
                ],
            },
            {
                "title": "",
                "rows": [
                    {
                        "type": "swatch",
                        "key": "theme_style",
                        "title": "主题风格",
                        "desc": "决定整体配色与底纹",
                        "options": self._theme_swatch_options(),
                    }
                ],
            },
            {
                "title": "排版",
                "rows": [
                    {
                        "type": "ticks",
                        "key": "font_size",
                        "title": "界面字号",
                        "desc": "统一调整界面与对话内容字号",
                        "min": -5,
                        "max": 10,
                        "step": 1,
                        "base": 14,
                        "unit": "px",
                        "hint": "点击档位直达 · 0 为基准（14px）",
                    },
                    {
                        "type": "select",
                        "key": "ui_font",
                        "title": "界面字体",
                        "desc": "用于导航、菜单和设置控件",
                        "font": True,
                        "options": self._font_options(),
                    },
                    {
                        "type": "select",
                        "key": "llm_font",
                        "title": "对话字体",
                        "desc": "用于提问和回答的正文",
                        "font": True,
                        "options": self._font_options(),
                    },
                    {
                        "type": "select",
                        "key": "chat_width",
                        "title": "对话区宽度",
                        "desc": "窗口过宽时限制内容宽度并居中",
                        "options": [
                            {"value": "narrow", "label": "窄"},
                            {"value": "standard", "label": "标准"},
                            {"value": "wide", "label": "宽"},
                            {"value": "full", "label": "不限宽"},
                        ],
                    },
                ],
            },
            {
                "title": "动效",
                "rows": [
                    {
                        "type": "select",
                        "key": "startup_animation",
                        "title": "启动动画",
                        "desc": "从已启用的动画插件中选择，下次启动时生效",
                        "options": self._animation_options,
                    },
                    {
                        "type": "switch",
                        "key": "early_entry",
                        "title": "就绪后提前进入主窗口",
                        "desc": "默认完整播放启动动画。开启后，窗口就绪时动画提前淡出。下次启动生效",
                    },
                    {
                        "type": "switch",
                        "key": "motion",
                        "title": "始终播放动效",
                        "desc": "系统关闭动画效果时仍播放过渡动画",
                    }
                ],
            },
        ]
        # 音乐紧跟主题：它是主题自带的属性，离得远会让人找不到
        music = self._music_section()
        if music is not None:
            sections.insert(2, music)
        return {"sections": sections}

    def _music_section(self) -> dict | None:
        """主题音乐：当前主题没有可用曲目时整块不出现"""
        tracks = self._music_tracks()
        if not tracks:
            return None
        playing = self._current_music_track()
        items = [
            {
                "key": f"track:{index}",
                "label": name,
                "playing": path == playing,
            }
            for index, (path, name) in enumerate(tracks)
        ]
        return {
            "title": "主题音乐",
            "desc": "关闭的曲目不会被播放，选择按插件记在 plugin_data",
            "rows": [
                {
                    "type": "range",
                    "key": "music_volume",
                    "title": "音量",
                    "desc": "背景音乐音量，0 为静音",
                    "min": 0,
                    "max": 100,
                    "step": 1,
                    "unit": "%",
                },
                {
                    "type": "list",
                    "key": "music_tracks",
                    "title": "",
                    "items": items,
                },
            ],
        }

    def _music_tracks(self) -> tuple:
        """当前主题的曲目清单 [(path, name), ...]"""
        from ....utils import theme_music_store
        from ....utils.theme_manager import theme_manager

        try:
            theme_id = theme_manager.get_current_theme_id()
            return tuple(theme_music_store.theme_tracks(theme_id))
        except Exception as e:  # noqa: BLE001 - 取不到就当作没有音乐
            logger.warning(f"[LLMSettingsCard] 读取主题曲目失败: {e}")
            return ()

    def _current_music_track(self) -> str:
        player = self._music_player()
        try:
            return str(player.current_track() or "") if player is not None else ""
        except Exception:  # noqa: BLE001
            return ""

    @staticmethod
    def _music_player():
        try:
            from ...theme_music_player import ThemeMusicPlayer

            return ThemeMusicPlayer.instance()
        except Exception:  # noqa: BLE001 - 播放器未初始化
            return None

    def _appearance_writers(self) -> dict:
        """外观页配置写入表（曲目开关按序号动态展开）"""
        writers = {
            "theme_mode": self._write_theme_mode,
            "theme_style": self._write_theme_style,
            "font_size": self._write_font_size,
            "ui_font": lambda v: self._write_font(self.cfg.ui_font_family, v),
            "llm_font": lambda v: self._write_font(self.cfg.llm_font_family, v),
            "chat_width": lambda v: self._write_appearance_option(self.cfg.ui_chat_width, v),
            "startup_animation": lambda v: self._write_appearance_option(self.cfg.ui_startup_animation, v),
            "early_entry": self._write_early_entry,
            "motion": self._write_motion,
            "music_volume": self._write_music_volume,
        }
        for index, (path, _name) in enumerate(self._music_tracks()):
            writers[f"track:{index}"] = lambda v, p=path: self._write_track_enabled(p, v)
        return writers

    def _write_music_volume(self, raw: str) -> None:
        try:
            value = int(float(raw))
        except (TypeError, ValueError):
            return
        if int(self.cfg.ui_music_volume.value) != value:
            self.cfg.set(self.cfg.ui_music_volume, value, save=True)
        self._on_music_volume_changed(value)

    def _write_track_enabled(self, path: str, raw: str) -> None:
        """单曲开关：禁用清单按主题存在 plugin_data"""
        from ....utils import theme_music_store
        from ....utils.theme_manager import theme_manager

        enabled = str(raw).lower() == "true"
        theme_id = theme_manager.get_current_theme_id()
        disabled = set(theme_music_store.load_disabled(theme_id))
        if enabled:
            disabled.discard(path)
        else:
            disabled.add(path)
        theme_music_store.save_disabled(theme_id, disabled)
        player = self._music_player()
        if player is not None:
            try:
                player.set_disabled_tracks(disabled)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[LLMSettingsCard] 更新禁用曲目失败: {e}")

    def _sync_music_playing(self) -> None:
        """按播放器当前曲目刷新列表高亮（进页时兜底，不依赖 trackChanged）"""
        section = getattr(self, "appearanceWebSection", None)
        if section is None:
            return
        playing = self._current_music_track()
        index = -1
        for i, (path, _name) in enumerate(self._music_tracks()):
            if path == playing:
                index = i
                break
        section.set_list_playing("music_tracks", index)

    def _on_music_track_changed(self, path: str) -> None:
        """播放切曲：只挪「正在播放」高亮，不重建页面"""
        section = getattr(self, "appearanceWebSection", None)
        if section is None or not path:
            return
        for index, (track_path, _name) in enumerate(self._music_tracks()):
            if track_path == path:
                section.set_list_playing("music_tracks", index)
                return
        section.set_list_playing("music_tracks", -1)

    def _theme_swatch_options(self) -> list:
        """当前深浅模式下的主题色块：在主题渐变底上叠加预览图

        首屏直接使用渐变色。相同图源只解码一次，完成后补齐所有引用它的主题。
        """
        from .theme_style_card import collect_theme_entries

        is_light = bool(self.cfg.ui_light_mode.value)
        options = []
        pending = {}
        for entry in collect_theme_entries(is_light):
            start = entry.get("grad_start") or entry.get("accent")
            end = entry.get("grad_end") or entry.get("accent")
            bg = f"linear-gradient(135deg, {start}, {end})" if start and end else "transparent"
            dots = [entry.get("accent")] if entry.get("accent") else []
            label = entry.get("name") or entry.get("id")
            badges = []
            if entry.get("has_video"):
                badges.append("video")
            if entry.get("has_music"):
                badges.append("music")
            source, stamp = _theme_preview_source(entry)
            image = ""
            if source:
                cached = _THEME_PREVIEW_CACHE.get(source)
                if cached is not None and cached[0] == stamp:
                    image = cached[1]
                else:
                    pending.setdefault((source, stamp), []).append(entry["id"])
            options.append(
                {
                    "value": entry["id"],
                    "label": label,
                    "bg": bg,
                    "dots": dots,
                    "badges": badges,
                    "image": image,
                }
            )
        self._pending_previews = pending
        return options

    def _font_options(self) -> list:
        """系统字体列表；空值 = 跟随系统"""
        from PyQt5.QtGui import QFontDatabase

        options = [{"value": "", "label": "跟随系统"}]
        try:
            families = QFontDatabase().families()
        except Exception:  # noqa: BLE001 - 取不到字体库时只留「跟随系统」
            return options
        options.extend({"value": name, "label": name} for name in families)
        return options

    def _appearance_values(self) -> dict:
        """外观页的配置快照"""
        from ....utils import theme_mode
        from ....utils.design_tokens import _LEGACY_FONT_SIZE_KEYS
        from ....utils.design_tokens import _DEFAULT_FONT_SIZE_KEY, FONT_SIZE_OPTIONS

        mode = str(self.cfg.ui_theme_mode.value or theme_mode.MODE_AUTO)
        if mode not in theme_mode.MODES:
            mode = theme_mode.MODE_AUTO
        key = self.cfg.ui_font_size.value
        key = _LEGACY_FONT_SIZE_KEYS.get(key, key)
        if key not in FONT_SIZE_OPTIONS:
            key = _DEFAULT_FONT_SIZE_KEY
        return {
            "theme_mode": mode,
            "theme_style": str(self.cfg.ui_theme_style.value or ""),
            "font_size": int(key),
            "ui_font": str(self.cfg.ui_font_family.value or ""),
            "llm_font": str(self.cfg.llm_font_family.value or ""),
            "chat_width": str(self.cfg.ui_chat_width.value or "standard"),
            "startup_animation": next(
                (o["value"] for o in self._animation_options if o["value"] == self.cfg.ui_startup_animation.value),
                "off",
            ),
            "early_entry": bool(self.cfg.ui_early_entry.value),
            "motion": bool(self.cfg.ui_motion_always_on.value),
            "music_volume": int(self.cfg.ui_music_volume.value or 0),
            **self._track_values(),
        }

    def _track_values(self) -> dict:
        """曲目开关的当前状态（True = 启用）"""
        from ....utils import theme_music_store
        from ....utils.theme_manager import theme_manager

        try:
            theme_id = theme_manager.get_current_theme_id()
            disabled = set(theme_music_store.load_disabled(theme_id))
        except Exception:  # noqa: BLE001
            return {}
        return {
            f"track:{index}": path not in disabled
            for index, (path, _name) in enumerate(self._music_tracks())
        }

    def _write_theme_mode(self, raw: str) -> None:
        """外观模式：写两个配置项 + 对齐主题 + 广播窗口刷新

        生效深浅变化时由 _on_light_mode_changed 同步色块和曲目。
        """
        from ....utils import theme_mode

        if str(self.cfg.ui_theme_mode.value) == str(raw):
            return
        theme_mode.set_mode(str(raw))

    def _write_theme_style(self, raw: str) -> None:
        if str(self.cfg.ui_theme_style.value) == str(raw):
            return
        self.cfg.set(self.cfg.ui_theme_style, str(raw), save=True)
        self._sync_appearance_theme()

    def _write_font_size(self, raw: str) -> None:
        try:
            value = str(int(float(raw)))
        except (TypeError, ValueError):
            return
        if str(self.cfg.ui_font_size.value) == value:
            return
        self.cfg.set(self.cfg.ui_font_size, value, save=True)

    def _write_font(self, item, raw: str) -> None:
        value = str(raw or "")
        if str(item.value or "") == value:
            return
        self.cfg.set(item, value, save=True)

    def _write_appearance_option(self, item, raw: str) -> None:
        if str(item.value) == str(raw):
            return
        self.cfg.set(item, str(raw), save=True)

    def _write_early_entry(self, raw: str) -> None:
        value = str(raw).lower() == "true"
        if bool(self.cfg.ui_early_entry.value) != value:
            self.cfg.set(self.cfg.ui_early_entry, value, save=True)

    def _write_motion(self, raw: str) -> None:
        value = str(raw).lower() == "true"
        if bool(self.cfg.ui_motion_always_on.value) != value:
            self.cfg.set(self.cfg.ui_motion_always_on, value, save=True)
        self._on_motion_override_changed(value)

    def _build_update_page(self):
        """更新页：产品介绍版本横幅 + 原有开关/单选/代理配置结构"""
        from drifox_zero.version_gate import HOST_PLUGIN_API_VERSION
        from .web_settings_page import SettingsWebPage

        update_layout = self._page_layouts["update"]
        update_layout.setSpacing(0)

        self.updateWebSection = SettingsWebPage(
            {
                "sections": [
                    {
                        "title": "",
                        "rows": [
                            {
                                "type": "update_hero",
                                "key": "version_info",
                                "eyebrow": "当前版本",
                                "title": f"DriFox {self.cfg.current_version}",
                                "meta": f"插件接口版本 {HOST_PLUGIN_API_VERSION}",
                                "actions": [
                                    {
                                        "label": "更新日志",
                                        "action": "open_changelog",
                                    },
                                    {
                                        "label": "检查更新",
                                        "action": "check_update",
                                        "primary": True,
                                    },
                                ],
                            },
                            {
                                "type": "switch",
                                "key": "auto_check_update",
                                "title": "自动更新检查",
                                "desc": "启动时自动检测新版本",
                            },
                            {
                                "type": "switch",
                                "key": "allow_beta_update",
                                "title": "接收 Beta 版更新",
                                "desc": "检查更新时包含 Beta 预览版",
                            },
                        ],
                    },
                    {
                        "title": "下载代理",
                        "rows": [
                            {
                                "type": "radio",
                                "key": "update_proxy_mode",
                                "title": "代理方式",
                                "desc": "决定安装包下载走哪条网络路径",
                                "options": [
                                    {
                                        "value": "direct",
                                        "title": "直连",
                                        "desc": "不使用代理，直接访问 GitHub",
                                    },
                                    {
                                        "value": "system",
                                        "title": "跟随系统",
                                        "desc": "读取系统代理设置",
                                    },
                                    {
                                        "value": "prefix",
                                        "title": "加速前缀",
                                        "desc": "经第三方镜像加速下载，适用于国内网络",
                                        "input": {
                                            "key": "update_proxy_prefix",
                                            "placeholder": "https://ghfast.top/",
                                            "button": {"label": "测试", "action": "test_proxy_prefix"},
                                        },
                                    },
                                    {
                                        "value": "http",
                                        "title": "手动代理",
                                        "desc": "指定 HTTP 代理地址（不支持 SOCKS5）",
                                        "input": {
                                            "key": "update_proxy_url",
                                            "placeholder": "http://127.0.0.1:7890",
                                            "button": {"label": "测试", "action": "test_proxy_http"},
                                        },
                                    },
                                ],
                            }
                        ],
                    },
                ]
            },
            values_provider=self._update_values,
            writers={
                "auto_check_update": lambda v: self._write_update_flag(
                    self.cfg.auto_check_update, v
                ),
                "allow_beta_update": lambda v: self._write_update_flag(
                    self.cfg.allow_beta_update, v
                ),
                "update_proxy_mode": self._write_proxy_mode,
                "update_proxy_prefix": lambda v: self._write_proxy_addr(
                    self.cfg.update_proxy_prefix, "prefix", v
                ),
                "update_proxy_url": lambda v: self._write_proxy_addr(
                    self.cfg.update_proxy_url, "http", v
                ),
            },
            actions={
                "check_update": self._on_check_update_clicked,
                "open_changelog": self._on_open_changelog,
                "test_proxy_prefix": lambda: self._test_proxy("test_proxy_prefix", "prefix"),
                "test_proxy_http": lambda: self._test_proxy("test_proxy_http", "http"),
            },
            parent=self,
        )
        update_layout.addWidget(self.updateWebSection)
        update_layout.addStretch(1)

    def _update_values(self) -> dict:
        """Web 区块的配置快照"""
        from ....dependencies import update_proxy as _update_proxy_service

        mode = str(self.cfg.update_proxy_mode.value or _update_proxy_service.MODE_DIRECT)
        if mode not in ("direct", "system", "prefix", "http"):
            mode = _update_proxy_service.MODE_DIRECT
        return {
            "auto_check_update": bool(self.cfg.auto_check_update.value),
            "allow_beta_update": bool(self.cfg.allow_beta_update.value),
            "update_proxy_mode": mode,
            "update_proxy_prefix": str(self.cfg.update_proxy_prefix.value or ""),
            "update_proxy_url": str(self.cfg.update_proxy_url.value or ""),
        }

    def _write_proxy_mode(self, raw: str) -> None:
        """代理方式单选：必须 save=True，赋值只改内存不落盘"""
        if str(self.cfg.update_proxy_mode.value) == str(raw):
            return
        self.cfg.set(self.cfg.update_proxy_mode, str(raw), save=True)

    def _write_proxy_addr(self, item, mode: str, raw: str) -> None:
        """代理地址提交：空值允许（运行时退化为直连），非空必须过校验"""
        from ....qt.info_bar import InfoBar, InfoBarPosition

        from ....dependencies import update_proxy as _update_proxy_service

        addr = str(raw or "").strip()
        if not addr:
            self.cfg.set(item, "", save=True)
            return
        ok, msg = _update_proxy_service.validate(mode, addr)
        if not ok:
            InfoBar.error(
                title="地址无效",
                content=msg,
                position=InfoBarPosition.BOTTOM,
                duration=3000,
                parent=self.window() or self,
            ).show()
            return
        self.cfg.set(item, addr, save=True)

    def _test_proxy(self, action: str, mode: str) -> None:
        """连通性测试：后台线程发起真实请求，结果回主线程弹提示"""
        import threading

        from PyQt5.QtCore import QMetaObject, Qt
        from ....qt.info_bar import InfoBar, InfoBarPosition

        from ....dependencies import update_proxy as _update_proxy_service

        item = (
            self.cfg.update_proxy_prefix
            if mode == _update_proxy_service.MODE_PREFIX
            else self.cfg.update_proxy_url
        )
        addr = str(item.value or "").strip()
        ok, msg = _update_proxy_service.validate(mode, addr)
        if not ok:
            InfoBar.error(
                title="无法测试",
                content=msg,
                position=InfoBarPosition.BOTTOM,
                duration=3000,
                parent=self.window() or self,
            ).show()
            return

        section = getattr(self, "updateWebSection", None)
        if section is not None:
            section.set_action_state(action, True, "测试中")

        label = "加速前缀" if mode == _update_proxy_service.MODE_PREFIX else "手动代理"

        def _worker():
            try:
                passed, message = _update_proxy_service.test_connection(mode, addr)
            except Exception as e:  # noqa: BLE001 - 探测失败不该打死线程
                logger.warning(f"[UpdateProxy] 连通性测试异常: {e}")
                passed, message = False, f"失败: {e}"
            # 跨线程回主线程（工作线程不能直接碰 widget）
            self._proxy_test_result = (action, label, passed, message)
            QMetaObject.invokeMethod(self, "_on_proxy_test_done", Qt.QueuedConnection)

        threading.Thread(target=_worker, daemon=True, name="update-proxy-test").start()

    @pyqtSlot()
    def _on_proxy_test_done(self) -> None:
        """测试线程回到主线程：恢复按钮并提示结果"""
        from ....qt.info_bar import InfoBar, InfoBarPosition

        action, label, passed, message = getattr(self, "_proxy_test_result", ("", "", False, ""))
        section = getattr(self, "updateWebSection", None)
        if section is not None:
            section.set_action_state(action, False, "测试")
        if passed:
            InfoBar.success(
                title="连通性正常",
                content=f"{label}：{message}",
                position=InfoBarPosition.BOTTOM,
                duration=3000,
                parent=self.window() or self,
            ).show()
        else:
            InfoBar.error(
                title="连通性测试失败",
                content=f"{label}：{message}",
                position=InfoBarPosition.BOTTOM,
                duration=3000,
                parent=self.window() or self,
            ).show()

    def _write_update_flag(self, item, raw: str) -> None:
        """JS 开关回写配置（'true'/'false'）"""
        value = str(raw).lower() == "true"
        if bool(item.value) == value:
            return
        self.cfg.set(item, value, save=True)

    def _on_check_update_clicked(self) -> None:
        """手动检查更新；结果提示由 UpdateChecker 自己弹 InfoBar"""
        from ....update_checker import UpdateChecker

        checker = UpdateChecker(self.parent())
        checker.error.connect(self._on_update_error)
        checker.check_update()

    def _on_open_changelog(self) -> None:
        """弹窗展示发版日志内容（非打包环境优先读根目录 CHANGELOG.md）"""
        import os

        from PyQt5.QtWidgets import QDialog, QVBoxLayout, QTextBrowser

        from ....qt.info_bar import InfoBar, InfoBarPosition

        cur = os.path.dirname(os.path.abspath(__file__))
        candidates = []
        for _ in range(8):
            cand = os.path.join(cur, "CHANGELOG.md")
            if os.path.isfile(cand):
                candidates = [cand]
                break
            parent = os.path.dirname(cur)
            if parent == cur:
                break
            cur = parent
        text = ""
        for path in candidates:
            if os.path.isfile(path):
                try:
                    with open(path, encoding="utf-8") as f:
                        text = f.read()
                except OSError:
                    text = ""
                if text:
                    break
        if not text:
            InfoBar.info(
                title="发版日志",
                content=f"请到 GitHub Releases 查看：{getattr(self.cfg, 'github_repo', 'martin98-afk/DriFox')}",
                position=InfoBarPosition.BOTTOM,
                duration=3000,
                parent=self.window() or self,
            ).show()
            return
        dlg = QDialog(self.window() or self)
        dlg.setWindowTitle("发版日志")
        dlg.resize(760, 640)
        lay = QVBoxLayout(dlg)
        view = QTextBrowser(dlg)
        view.setOpenExternalLinks(True)
        view.setMarkdown(text)
        lay.addWidget(view)
        dlg.show()
        self._changelog_dialog = dlg

    def _on_update_error(self, msg: str) -> None:
        """检查失败的用户提示（UpdateChecker 只发信号，不自弹）"""
        from ....qt.info_bar import InfoBar, InfoBarPosition

        InfoBar.error(
            title="检查更新失败",
            content=msg,
            position=InfoBarPosition.BOTTOM,
            duration=3000,
            parent=self.window() or self,
        ).show()

    def _apply_appearance_to_page(self, tab_id: str):
        """懒构造页建好后立即对齐当前全局外观（字号/主题刷新只覆盖已存在的控件）"""
        page = self._page_widgets.get(tab_id)
        if page is None:
            return
        try:
            apply_font_size_to_widget(page, get_ui_font_size())
            icon_sz = scale_icon_size(16)
            for card in page.findChildren(SettingCard):
                card.setIconSize(icon_sz, icon_sz)
            for frame in page.findChildren(SystemCardFrame):
                if hasattr(frame, "refresh_style"):
                    frame.refresh_style()
        except Exception as e:  # noqa: BLE001 - 外观对齐失败不阻断页内容
            logger.warning(f"[LLMSettingsCard] {tab_id} 页外观对齐失败: {e}")

    def rebuild_plugin_cards(self, force: bool = False, *, preferred_plugin: str = ""):
        """刷新插件设置页（幂等）

        数据源是 PluginManager 全量插件清单（含没有 config_schema 的插件，
        它们仍可查看权限与关于），不再是「有设置卡的插件」子集。
        首次构建延迟到「插件设置页首次进入」：读清单 + 60+ 行挂载是一笔一次性
        开销，不该在打开设置的那一帧同步付。
        """
        # 不可见期的热重载事件在这里兑现：清单签名只覆盖骨架，插件设置卡实现
        # 与 config_schema 字段的变化不在签名里，非 force 会漏刷（2026-12-08）。
        # 页面从未建过时无需强制：首次进页走 _ensure_page_ready 的 force 路径。
        if getattr(self, "_plugin_refresh_pending", False):
            if self._plugin_cards_built:
                force = True
            self._plugin_refresh_pending = False
        self._sync_plugin_tabs()
        if not force and not self._plugin_cards_built:
            # 未进过插件页：容器与列表都还不该建（toggle_settings 每次打开都会走到这里）
            self._sync_plugin_nav_visibility()
            return
        self._ensure_plugins_page()
        if not self._sync_plugin_nav_visibility():
            return
        self._plugin_cards_built = True
        try:
            if preferred_plugin:
                self.pluginSettingsPage.reload(force=force, preferred_plugin=preferred_plugin)
            else:
                self.pluginSettingsPage.reload(force=force)
        except Exception as e:
            logger.warning(f"[LLMSettingsCard] 插件设置页刷新失败: {e}")



    def select_plugin_settings(self, plugin: str, *, tab: str, section: str) -> bool:
        """先校验并准备目标，再切页。未指定入口时优先选择本插件优先级最高的独立页。"""
        self._sync_plugin_tabs()
        targets = {info.tab_id: key for key, info in self._plugin_tab_infos.items() if info.plugin_name == plugin}
        if tab or (targets and not section):
            if tab and tab not in targets:
                return False
            key = targets[tab] if tab else max(targets.values(), key=lambda k: self._plugin_tab_infos[k].priority)
            self._ensure_page_ready(key)
            if key not in self._plugin_tab_pages:
                return False
        else:
            key = "plugins"
            if key not in self._page_ready:
                self._ensure_page_ready(key, preferred_plugin=plugin)
            elif self._plugin_refresh_pending or not self._nav_search.text().strip():
                self.rebuild_plugin_cards(preferred_plugin=plugin)
            page = self.pluginSettingsPage
            if page is None or not page.select_plugin(plugin, section or "auto"):
                return False
        if self._nav_buttons[key].isHidden():
            self._nav_search.clear()
        self._set_active_page(key)
        return self._current_tab == key

    def showing_plugin_settings(self, plugin: str) -> bool:
        if self._current_tab == "plugins":
            return self.pluginSettingsPage is not None and self.pluginSettingsPage.selected_plugin() == plugin
        info = self._plugin_tab_infos.get(self._current_tab)
        return info is not None and info.plugin_name == plugin

    def _ensure_plugins_page(self):
        """插件设置页容器懒建（幂等）：首次进插件页时才建列表及筛选控件

        容器下沉收益：实测 5.7ms + 一片 chips 控件。列表数据仍由
        rebuild_plugin_cards 随后的 reload 拉取，两段成本都推给首次进页。
        """
        if getattr(self, "pluginSettingsPage", None) is not None:
            return
        from .plugin_settings_page import PluginSettingsPage

        page = PluginSettingsPage(self)
        self.pluginSettingsPage = page
        self._plugin_cards_widget = page  # 兼容既有可见性控制
        self._page_layouts["plugins"].addWidget(page, 1)
        self._sync_plugin_nav_visibility()
        # 首次进插件页时 _apply_fullwidth_mode 早于本函数执行（_set_active_page →
        # 全宽模式 → 进页准备），那时 page 还不存在；建好后补一次，顶部条才会搬进左栏。
        if self._current_tab == "plugins":
            self._apply_fullwidth_mode("plugins")

    def _register_list_card(self, card):
        """懒构造卡片补入手风琴表 + 单卡包装（增量，防已包卡重复包）"""
        self._list_cards.append(card)
        self._wrap_list_card_accordion(card)


    def _build_context_page(self):
        """构建透明的上下文流水线工作台，配置与运行时注册表共用一份状态。"""
        if self.__dict__.get("_context_pipeline_page") is not None:
            return
        from .context_pipeline_page import ContextPipelinePage

        page = ContextPipelinePage(self, self)
        self._context_pipeline_page = page
        layout = self._page_layouts["context"]
        layout.setContentsMargins(0, 4, 6, 4)
        layout.setSpacing(0)
        layout.addWidget(page)
        layout.addStretch(1)

    def _refresh_context_page(self) -> None:
        """插件清单变化时刷新上下文流水线运行时数据（页未建则跳过）"""
        page = self.__dict__.get("_context_pipeline_page")
        if page is not None:
            page.refresh_runtime()

    def _apply_list_accordion(self):
        """为列表形式配置卡片应用手风琴效果

        包装每个 ExpandSettingCard 子类的 setExpand 方法：展开某张卡片时，
        自动收起其他已展开的列表卡片，并把当前卡片的 header 滚到弹窗顶部。
        点击已展开卡片头部仍可正常收起。
        """
        for card in self._list_cards:
            self._wrap_list_card_accordion(card)

    def _wrap_list_card_accordion(self, card):
        """单卡手风琴包装（增量入口：懒构造分页补建时只包新卡，防套娃）"""
        original_set_expand = card.setExpand

        def _siblings():
            # 实时求值：懒构造页的卡片在包装之后才入场，快照会让后入场兄弟
            # 不被「展开一个收起其他」覆盖（手风琴语义缺失）
            return [c for c in self._list_cards if c is not card]

        def _wrapped_set_expand(is_expand, _orig=original_set_expand, _sibs=_siblings, _card=card):
            if is_expand:
                for sib in _sibs():
                    if sib.isExpand:
                        sib.setExpand(False)
            _orig(is_expand)
            # 展开后等动画/布局稳定，再把卡片内的「焦点 item」滚到弹窗顶部
            # 例如：ProviderListSettingCard 滚到默认 provider；其他卡片 fallback 到第一项
            if is_expand:
                # 界面控件展开动画通常 200ms+，等动画结束再算坐标
                QTimer.singleShot(350, lambda c=_card: self._scroll_focus_item_to_top(c))

        card.setExpand = _wrapped_set_expand

        # 两张开关卡都保持折叠（用户要求），点标题展开即可。
        # 若以后要恢复默认展开，必须在包装完成之后调用 setExpand——
        # 那样走的是包装版，手风琴语义才成立（会先收起其他已展开的列表卡片）。

    def _ensure_hot_reload_connected(self):
        """订阅插件热重载广播，让设置面板在热重载后就地刷新

        ⚠️ 不能在 __init__ / _apply_list_accordion 里调：那会触发
        PluginHostService 单例的惰性初始化，连带拉起 AgentManager 全量加载
        智能体并启动 watchfiles 监听（实测 ~330ms，且是不必要的副作用）。
        放到首次显示阶段，此时服务早已由主窗口初始化完毕。

        面板不可见时跳过重建——下次打开时 rebuild_plugin_cards 会因内容
        签名变化自动刷新，没必要在后台付这份开销。
        连续热重载用 350ms 去抖合并，避免一次批量更新触发多次全量重建。
        """
        if getattr(self, "_hot_reload_connected", False):
            return
        try:
            from ....dependencies import ui_control

            self._hot_reload_connected = True
            self._hot_reload_timer = QTimer(self)
            self._hot_reload_timer.setSingleShot(True)
            self._hot_reload_timer.setInterval(350)
            self._hot_reload_timer.timeout.connect(self._refresh_after_hot_reload)
            self.destroyed.connect(ui_control.subscribe(self._on_plugin_changed))
        except Exception as e:
            logger.warning(f"[LLMSettingsCard] 订阅插件热重载广播失败: {e}")

    def _on_plugin_changed(self, payload: dict):
        """插件变更广播回调（去重后统一刷新）
        面板不可见时不能直接丢弃：热重载可能只改了设置卡实现或 config_schema，
        清单签名不变，下次打开设置的非 force reload 会判定「无变化」跳过重建。
        置脏标记，由 rebuild_plugin_cards 消费为强制重建。
        """
        if getattr(self, "_suppress_plugin_changed", False):
            return
        self._nav_plugin_index = None
        if not self.isVisible():
            self._plugin_refresh_pending = True
            return
        self._hot_reload_timer.start()



    def _refresh_after_hot_reload(self):
        if not self.isVisible():
            # 去抖窗口内面板被关掉：事件同样不能丢，转成下次打开时的强制重建
            self._plugin_refresh_pending = True
            return
        try:
            # 热重载会销毁旧控件。仅恢复仍在高亮的当前配置项，不重放已离开的跳转。
            from PyQt5 import sip

            item = self.__dict__.get("_last_search_item")
            marker = getattr(self.window(), "_settings_highlight", None)
            restore = (
                item is not None
                and item.plugin
                and item.section == "config"
                and marker is not None
                and not sip.isdeleted(marker)
                and marker.isVisible()
                and self.showing_plugin_settings(item.plugin)
            )
            self.rebuild_plugin_cards(force=True)
            if restore and self.showing_plugin_settings(item.plugin) and self._current_result() == item:
                self.pluginSettingsPage.reveal_setting(item)
            # 只刷新已访问过的上下文页（未建页首次进页时自己会付）
            if "context" in self._page_ready:
                self._refresh_context_page()
            logger.info("[LLMSettingsCard] 插件热重载后已刷新设置面板")
            self._plugin_refresh_pending = False
        except Exception as e:
            logger.warning(f"[LLMSettingsCard] 热重载后刷新设置面板失败: {e}")

    def _scroll_focus_item_to_top(self, card):
        """把卡片 header 滚到所在分页滚动区顶部，让卡片标题 + 下方 item 都在可见区

        分页改造后每页有独立 QScrollArea：优先向上找卡片祖先滚动区，
        找不到时回退基类 scroll_area。
        ExpandSettingCard.card 是 HeaderSettingCard（含卡片标题行），
        滚到它的顶部后，下方 item list 自然跟在后面同时显示。
        """
        try:
            scroll_area = self._ancestor_scroll_area(card) or self.scroll_area
            if scroll_area is None:
                return
            content_widget = scroll_area.widget()
            if content_widget is None:
                return
            # ExpandSettingCard 自带的 header widget（含图标/标题/展开按钮）
            header_widget = getattr(card, "card", None)
            if header_widget is None:
                return
            doc_y = header_widget.mapTo(content_widget, QPoint(0, 0)).y()
            # header 顶部对齐视窗顶部，留 5px 边距
            target = max(0, doc_y - 5)
            scroll_area.verticalScrollBar().setValue(target)
        except Exception:
            pass

    # ── 左侧导航 + 分页 ──────────────────────────────

    def _build_side_nav(self) -> QFrame:
        """构建左侧导航面板：分组标题 + 图标导航项，顶部对齐，超高可滚动"""
        self._nav_buttons = {}
        self._nav_group_labels = []
        self._nav_order = []  # 页序（供相邻页预热定位）
        nav = QFrame(self)
        nav.setObjectName("settingsSideNav")
        nav.setStyleSheet(self._nav_frame_style())

        outer = QVBoxLayout(nav)
        outer.setContentsMargins(9, 9, 9, 4)
        outer.setSpacing(5)
        self._nav_title = QLabel("系统设置", nav)
        self._nav_title.setObjectName("settingsNavTitle")
        self._nav_title.setVisible(False)
        outer.addWidget(self._nav_title)
        self._nav_search = SearchLineEdit(nav)
        self._nav_search.setPlaceholderText("搜索设置")
        self._nav_search.setAccessibleName("搜索设置项和完整路径")
        self._nav_search.setClearButtonEnabled(True)
        self._nav_search.setStyleSheet(self._nav_search_style())
        # SearchLineEdit 的回车和放大镜都会发出 searchSignal。
        self._nav_search.searchSignal.connect(self._open_nav_match)
        self._nav_matches: list[str] = []
        self._nav_match = None
        self._nav_search.installEventFilter(self)
        self._nav_search.setToolTip("↑ ↓ 选择，PgUp / PgDn 翻页，回车打开，Esc 清空")
        self._nav_search.textChanged.connect(self._cancel_search_feedback)
        outer.addWidget(self._nav_search)

        # 分组数变多后高度可能超过卡片可视区，导航自身可滚动（内容与分页共用滚动条样式）
        scroll = QScrollArea(nav)
        scroll.setWidgetResizable(True)
        install_fast_wheel(scroll)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setStyleSheet(SystemCardFrame._scroll_style())

        body = QWidget()
        body.setObjectName("settingsNavBody")
        body.setAttribute(Qt.WA_StyledBackground, True)
        body.setStyleSheet("QWidget#settingsNavBody { background: transparent; }")
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(0, 2, 3, 6)
        body_layout.setSpacing(2)

        for group_title, items in self.NAV_GROUPS:
            if group_title:
                label = QLabel(group_title, body)
                label.setStyleSheet(self._nav_group_style())
                self._nav_group_labels.append(label)
                body_layout.addWidget(label)
            for tab_id, tab_name, icon_src in items:
                btn = _SettingsNavButton(body)
                btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
                btn.setIcon(self._resolve_nav_icon(icon_src))
                btn.setIconSize(QSize(18, 18))
                btn.setText(tab_name)
                btn.setFixedHeight(36)
                # 高度固定、宽度铺满导航整行：选中态色块长度不再随文字长短变化
                btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
                btn.setCursor(Qt.PointingHandCursor)
                # 字体由导航面板统一提供，选中和悬停由按钮绘制。
                btn.setObjectName("settingsNavBtn")
                btn.setProperty("active", "false")
                btn.clicked.connect(lambda _checked=False, tid=tab_id: self._open_nav_page(tid))
                body_layout.addWidget(btn)
                self._nav_buttons[tab_id] = btn
                self._nav_order.append(tab_id)
        self._nav_empty = QLabel("没有匹配的设置", body)
        self._nav_empty.setAlignment(Qt.AlignCenter)
        self._nav_empty.hide()
        body_layout.addWidget(self._nav_empty)
        self._has_plugins = False
        self._nav_plugins = []
        self._nav_plugin_matches: set[str] = set()
        self._search_results = None
        self._pending_search = None
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(self._flush_search)
        self._nav_search.textChanged.connect(self._filter_nav)
        body_layout.addStretch(1)

        scroll.setWidget(body)
        # 内容层不透明实底（启用 Qt 滚动 blit），必须在 setWidget 之后
        self._nav_scroll = scroll
        self._apply_page_surface(scroll)
        outer.addWidget(scroll)
        self._nav_back_btn = QToolButton(nav)
        self._nav_back_btn.setObjectName("settingsNavBackBtn")
        self._nav_back_btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self._nav_back_btn.setIcon(AppIcon.RETURN.qicon())
        self._nav_back_btn.setIconSize(QSize(16, 16))
        self._nav_back_btn.setText("返回对话")
        self._nav_back_btn.setToolTip("返回对话")
        self._nav_back_btn.setAccessibleName("返回对话")
        self._nav_back_btn.setFixedHeight(36)
        self._nav_back_btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._nav_back_btn.setCursor(Qt.PointingHandCursor)
        self._nav_back_btn.setVisible(False)
        self._nav_back_btn.clicked.connect(self._on_fullwindow_back_clicked)
        outer.addWidget(self._nav_back_btn)
        self._nav_outer_layout = outer
        # 宽度按最长项自适应（sizeHint 已含图标/文字/内边距，只补左侧指示条与外边距）
        widest = max((btn.sizeHint().width() for btn in self._nav_buttons.values()), default=150)
        nav.setFixedWidth(self._nav_target_width(widest))
        self._nav_full_width = nav.width()  # 全宽模式收起/展开动画的目标宽度
        self._nav_frame = nav
        # 供动态插件 tab 按钮插入（_sync_plugin_tabs）
        self._nav_body_layout = body_layout
        return nav

    def _settings_search_index(self):
        """按当前插件声明复用索引。插件重新加载、标签页和表单注册更新时失效。"""
        from ....dependencies import config_schemas, plugin_display
        from ....ui_plugin_registry import UIPluginRegistry
        from .setting_search import SettingsIndex

        cards = UIPluginRegistry.get_instance().get_settings_cards()
        schemas = config_schemas.list_schemas()
        snapshot = (cards, schemas, list(self._plugin_tab_infos.values()))
        cached = self.__dict__.get("_nav_plugin_index")
        if cached is None or cached[0] != snapshot:
            index = SettingsIndex(self, cards, schemas, plugin_display.plugin_display_name)
            self._nav_plugin_index = (snapshot, index)
        return self._nav_plugin_index[1]

    def _filter_nav(self) -> None:
        words = self._nav_search.text().casefold().split()
        self._nav_plugin_matches = set()
        self._pending_search = None
        nav_terms = {}
        if words:
            index = self._settings_search_index()
            nav_terms = index.nav_terms
            self._nav_plugin_matches, groups = index.candidates(words)
            self._pending_search = (index, words, groups)
        matches = []
        for label, (group, items) in zip(self._nav_group_labels, self.NAV_GROUPS):
            keys = [key for key, _, _ in items]
            if "plugins" in keys:
                keys.extend(self._plugin_tab_infos)
            group_match = False
            for key in keys:
                button = self._nav_buttons[key]
                match = not words or all(word in nav_terms.get(key, "") for word in words)
                if key == "plugins":
                    match = self._has_plugins and (match or bool(self._nav_plugin_matches))
                button.setVisible(match)
                if match:
                    matches.append(key)
                    group_match = True
            label.setVisible(group_match)
        self._nav_empty.setVisible(not matches)
        self._nav_matches = matches
        query = "".join(words)
        target = next((key for key in matches if self._nav_buttons[key].text().casefold() == query), None)
        if target is None and self._nav_plugin_matches:
            target = next((key for key in matches if key != "plugins"), None)
        if query in {"密钥", "模型", "api", "apikey", "key"} and "provider" in matches:
            target = "provider"
        self._mark_nav_match((target or matches[0]) if words and matches else None)
        if words:
            # 合并输入法同一轮事件的多次更新。回车、方向键和鼠标均会先取最新候选。
            self._search_timer.start()
        else:
            self._search_timer.stop()
            if self._search_results is not None:
                self._search_results.hide()
                self._search_results.replace([])
            self._nav_scroll.show()

    def _flush_search(self):
        if self._pending_search is None:
            return
        from .setting_results import SettingResults

        self._search_timer.stop()
        index, words, groups = self._pending_search
        self._pending_search = None
        items = index.results(words, groups)
        query = "".join(words)
        if self._search_results is None:
            view = self._search_results = SettingResults(self._nav_frame)
            view.chosen.connect(self._choose_result)
            self._nav_frame.layout().insertWidget(self._nav_frame.layout().indexOf(self._nav_scroll), view, 1)
        self._nav_scroll.setVisible(not items)
        self._search_results.setVisible(bool(items))
        self._search_results.replace(items, query)
        if items:
            current = self._search_results.current_item()
            self._mark_nav_match(current.tab if current else None)
        else:
            self._nav_empty.show()
            self._mark_nav_match(None)

    def _current_result(self):
        self._flush_search()
        if self._search_results is not None and not self._search_results.isHidden():
            return self._search_results.current_item()
        return None

    def _choose_result(self, item):
        if not item:
            return
        if self._pending_search is not None:
            self._flush_search()
            if item not in self._search_results.model().items:
                return
        self._dismiss_search_notice()
        self._mark_nav_match(item.tab)
        self._last_search_item = item
        if item.plugin:
            if not self.select_plugin_settings(item.plugin, tab="", section=item.section):
                self._unavailable_setting(item)
            elif not self.pluginSettingsPage.reveal_setting(item):
                self._unavailable_setting(item)
            return
        if not item.key:
            self._nav_buttons[item.tab].click()
            return
        self._set_active_page(item.tab)
        if item.tab.startswith("tab:"):
            from .setting_results import reveal_custom

            # 独立页的动态行可能在 showEvent 中加载（如快捷键列表）。
            panel = self._plugin_tab_pages.get(item.tab)
            if panel is not None:
                def after_show():
                    from PyQt5 import sip

                    if sip.isdeleted(self) or sip.isdeleted(panel):
                        return
                    if self._current_tab != item.tab or self._last_search_item != item:
                        return
                    if not reveal_custom(panel, item):
                        self._unavailable_setting(item)

                QTimer.singleShot(0, after_show)
            else:
                self._unavailable_setting(item)
        else:
            self._reveal_row(item.tab, item.key)

    def _cancel_search_feedback(self):
        # 独立设置页可能仍在等待 showEvent 完成，换词或关闭后忽略上一轮的延迟定位。
        self._last_search_item = None
        self._dismiss_search_notice()

    def _dismiss_search_notice(self):
        from PyQt5 import sip

        notice = self.__dict__.pop("_search_notice", None)
        if notice is not None and not sip.isdeleted(notice):
            notice.close()

    def _unavailable_setting(self, item):
        from ....qt.info_bar import InfoBar, InfoBarPosition

        self._dismiss_search_notice()
        self._search_notice = InfoBar.warning(
            "暂时无法定位",
            f"「{item.title}」当前不可见，请检查插件状态和面板中的显示条件。",
            parent=self.window(),
            duration=3500,
            position=InfoBarPosition.BOTTOM,
        )

    def _reveal_row(self, tab, key):
        if tab == "context":
            section = self.__dict__.get("_context_pipeline_page")
            if section is not None:
                section.reveal_setting(key)
            return
        section = self.personalInfoPage if tab == "personal" else getattr(self, f"{tab}WebSection", None)
        if section is None:
            return
        if tab == "appearance" and key in {"music_volume", "music_tracks"} and not self._music_tracks():
            self._search_hint(section, "当前主题没有可用曲目。选择带音乐的主题后即可调整音量和曲目。")
            return
        if tab == "provider" and not self._prepare_provider_result(section, key):
            return
        section.reveal_setting(key)

    def _prepare_provider_result(self, section, key):
        form = self.__dict__.get("_active_provider_form")
        if key.startswith("pe:"):
            # 复用正在编辑的表单，绝不因定位而丢弃草稿、发起请求或保存配置。
            if form is None:
                self.llmProviderCard.presetPicked.emit("__custom__")
                form = self.__dict__.get("_active_provider_form")
            if form is None or (key == "pe:field:capability" and form.preset_provider):
                self._search_hint(section, "请在自定义供应商表单中查看此项。")
                return False
        elif form is not None and key != "catalog_refresh":
            self._search_hint(section, "当前正在编辑供应商。请先保存或退出表单，再打开列表中的设置。")
            return False
        elif key == "add_custom":
            self.llmProviderCard.showAddProviderCard.emit()
        elif self.__dict__.get("_provider_view_request") == "wall" and key != "provider_search":
            self.providerInlineLeaveRequested.emit()
        return True

    def _search_hint(self, section, text):
        from ....qt.info_bar import InfoBar, InfoBarPosition

        section.clear_search_target()
        self._dismiss_search_notice()
        self._search_notice = InfoBar.info(
            "暂时无法定位", text, parent=self.window(), position=InfoBarPosition.BOTTOM, duration=3500
        )

    def _mark_nav_match(self, key) -> None:
        """立即标记键盘候选，回车才切页，避免浏览时丢失正在编辑的设置。"""
        self._nav_match = key
        for tab, button in self._nav_buttons.items():
            selected = tab == key and self._nav_search.hasFocus()
            button.set_search_target(selected)
            if selected:
                self._nav_scroll.ensureWidgetVisible(button, 0, 4)

    def _open_nav_page(self, tab_id: str) -> None:
        result = self._current_result()
        if tab_id == "plugins" and len(self._nav_plugin_matches) == 1:
            plugin = next(iter(self._nav_plugin_matches))
            if self.select_plugin_settings(plugin, tab="", section="auto"):
                if result and result.plugin == plugin:
                    self.pluginSettingsPage.reveal_setting(result)
                return
        self._set_active_page(tab_id)
        if tab_id == "plugins" and len(self._nav_plugin_matches) > 1 and self.pluginSettingsPage is not None:
            self.pluginSettingsPage.show_search_results(self._nav_search.text())
        elif result and result.tab == tab_id and result.key:
            self._reveal_row(tab_id, result.key)

    def _open_nav_match(self) -> None:
        self._choose_result(self._current_result())

    @staticmethod
    def _resolve_nav_icon(icon_src) -> QIcon:
        """导航图标源 → QIcon：字符串走主题感知资源图标，AppIcon 枚举走动态主题图标"""
        if isinstance(icon_src, AppIcon):
            return icon_src.qicon()
        if isinstance(icon_src, str):
            return get_icon(icon_src)
        # ThemeIcon.icon() 在调用瞬间把当前主题烧进静态 QIcon（文件名含颜色），
        # 主题切换后颜色不更新；qicon() 返回 QIconEngine 动态包装，绘制时按主题取色
        if hasattr(icon_src, "qicon"):
            return icon_src.qicon()
        return icon_src.icon() if hasattr(icon_src, "icon") else icon_src

    @classmethod
    def _resolve_plugin_tab_icon(cls, info) -> QIcon:
        """插件 tab 图标：显式 icon → 所属插件 manifest 图标（按主题）→ 默认应用图标"""
        if info.icon is not None:
            return cls._resolve_nav_icon(info.icon)
        try:
            from ....qt.config import isDarkTheme

            from ....dependencies import plugin_catalog

            pm = plugin_catalog
            plugin = pm.get_plugin(info.plugin_name) if pm.is_initialized() else None
            icon_config = getattr(plugin, "icon_config", None) if plugin else None
            if icon_config:
                icon_path = icon_config.get("dark" if isDarkTheme() else "light")
                if icon_path:
                    icon = QIcon(str(icon_path))
                    if not icon.isNull():
                        return icon
        except Exception:
            pass
        return cls._resolve_nav_icon(AppIcon.APPLICATION)

    def _refresh_plugin_tab_icons(self) -> None:
        """主题切换后重解码插件文件图标（显式资源图标自带主题感知，跳过）"""
        for key, info in self.__dict__.get("_plugin_tab_infos", {}).items():
            if info.icon is not None:
                continue
            btn = self.__dict__.get("_nav_buttons", {}).get(key)
            if btn is not None:
                btn.setIcon(self._resolve_plugin_tab_icon(info))

    @staticmethod
    def _apply_page_surface(scroll):
        make_scroll_content_opaque(scroll.widget(), Colors.CARD_BG.format(alpha=255), 230, Colors.CONTENT_BG)

    def _ensure_page_container(self, tab_id: str) -> QWidget:
        page = self._page_widgets.get(tab_id)
        if page is not None:
            return page
        if tab_id == "plugins":
            # 两栏各自滚动，直接把插件页布局挂到分页容器。
            page = QWidget(self)
            page.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
            layout = QVBoxLayout(page)
            layout.setContentsMargins(0, 0, 0, 0)
        else:
            page, layout = self._make_page()
        self._page_widgets[tab_id] = page
        self._page_layouts[tab_id] = layout
        self._pages_stack.addWidget(page)
        return page

    def _make_page(self) -> tuple:
        """创建单个分页：独立 QScrollArea + 垂直内容布局"""
        page = QScrollArea(self)
        page.setWidgetResizable(True)
        install_fast_wheel(page)
        page.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        page.setStyleSheet(SystemCardFrame._scroll_style())

        inner = QWidget()
        inner.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(inner)
        layout.setContentsMargins(0, 4, 6, 4)
        layout.setSpacing(0)
        page.setWidget(inner)
        # 内容层不透明实底（启用 Qt 滚动 blit），必须在 setWidget 之后
        self._apply_page_surface(page)
        return page, layout

    def _page_max_width(self, tab_id: str) -> int:
        """当前分页的最大内容宽度（px）。"""
        return int(
            self._PAGE_MAX_WIDTHS.get(tab_id, self._DEFAULT_PAGE_MAX_WIDTH)
            or self._DEFAULT_PAGE_MAX_WIDTH
        )

    def _sync_page_column_width(self) -> None:
        """将页标题条和分页堆栈限制在当前页的最大宽度内并水平居中。

        通过 pages_column 布局的左右 margin 对称补偿实现：不改动子控件尺寸策略
        和父子关系，滚动区本身始终撑满 pages_column 剩余宽度，留白与底色一体。
        """
        col = self.__dict__.get("_pages_column")
        if col is None:
            return
        lay = col.layout()
        if lay is None:
            return
        try:
            w = col.width()
            if w <= 0:
                return
            m = lay.contentsMargins()
            pad = max(0, (w - self._page_max_width(self.__dict__.get("_current_tab", ""))) // 2)
            if (m.left(), m.right()) != (pad, pad):
                lay.setContentsMargins(pad, m.top(), pad, m.bottom())
        except RuntimeError:
            pass

    def eventFilter(self, obj, event):  # noqa: N802 - Qt 回调
        if obj is self.__dict__.get("_nav_search"):
            if event.type() in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
                self._mark_nav_match(self._nav_match)
            elif event.type() in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress) and obj.text():
                key = event.key()
                if key == Qt.Key.Key_Escape:
                    event.accept()
                    if event.type() == QEvent.Type.KeyPress:
                        obj.clear()
                    return True
                page_keys = (Qt.Key.Key_PageDown, Qt.Key.Key_PageUp)
                if key in (Qt.Key.Key_Down, Qt.Key.Key_Up, *page_keys) and not event.modifiers():
                    event.accept()
                    if event.type() == QEvent.Type.KeyPress and self._current_result():
                        view = self._search_results
                        assert view is not None
                        move = view.move_page if key in page_keys else view.move_result
                        item = move(1 if key in (Qt.Key.Key_Down, Qt.Key.Key_PageDown) else -1)
                        if item is not None:
                            self._mark_nav_match(item.tab)
                    return True
        if (
            obj is self.__dict__.get("_pages_column")
            and event.type() in (QEvent.Resize, QEvent.Show)
        ):
            self._sync_page_column_width()
        return super().eventFilter(obj, event)

    def _set_active_page(self, tab_id: str):
        """切换左侧导航到指定分页"""
        if tab_id == self._current_tab == "plugins":
            self._apply_fullwidth_mode(tab_id)
            return
        if tab_id not in self._nav_buttons or self._current_tab == tab_id:
            return
        self._dismiss_search_notice()
        if (
            self.__dict__.get("_current_tab") == "provider"
            and tab_id != "provider"
            # 用户按搜索结果暂时离开时保留编辑中的表单，返回同一个字段无需重填。
            and not (self.__dict__.get("_active_provider_form") is not None and self._nav_search.text().strip())
            and self.is_provider_inline_active()
        ):
            self.providerInlineLeaveRequested.emit()
            if self.is_provider_inline_active():
                self.end_provider_inline(refresh=False)
        self._current_tab = tab_id
        if tab_id == "provider" and self.llmProviderCard._pending_refresh:
            # 在页面 showEvent 恢复 WebView 之前送入最新数据，避免先显示空列表。
            self.llmProviderCard._refresh_items()
        self._pages_stack.setCurrentWidget(self._ensure_page_container(tab_id))
        self._sync_page_column_width()
        if tab_id == "common" and getattr(self, "commonWebSection", None) is not None:
            options = self._runtime_options()
            if options != self._agent_runtime_options:
                self._agent_runtime_options = options
                self.commonWebSection.set_options("agent_runtime", options)
        # 首次进入由下方懒建页面时读取选项。只有已建好的页面才需要补齐插件变化。
        if tab_id == "appearance" and "appearance" in self._page_ready:
            from ....startup_animation import animation_options

            options = animation_options()
            if options != self._animation_options:
                self._animation_options = options
                self.appearanceWebSection.set_options("startup_animation", options)
            # 播放器可能在本页构建之后才加载曲目，进页时补一次「正在播放」
            self._sync_music_playing()
        self._update_nav_styles()
        self._apply_fullwidth_mode(tab_id)
        self._expand_page_cards(tab_id)
        self.tabChanged.emit(tab_id)

    @staticmethod
    def _is_fullwidth_tab(tab_id: str) -> bool:
        """仅内置插件页独占全宽；插件注册大 tab 保持导航可见（用户反馈 2026-11-08）"""
        return tab_id == "plugins"

    def _nav_target_width(self, widest: int) -> int:
        """导航栏宽度：整窗模式放宽到 240px 起，其余保持原自适应区间。"""
        if self.__dict__.get("_fullwindow_mode", False):
            return max(self._FULLWINDOW_NAV_WIDTH, min(280, widest + 24))
        return max(self._NAV_WIDTH_MIN, min(self._NAV_WIDTH_MAX, widest + 20))

    def set_fullwindow_mode(self, enabled: bool) -> None:
        """切换整窗显示模式：隐藏卡片头部，导航常驻，左下角显示返回按钮。"""
        enabled = bool(enabled)
        if bool(self.__dict__.get("_fullwindow_mode", False)) == enabled:
            return
        self._fullwindow_mode = enabled
        # 工作台撑满期间宿主不可见，显式重开也不会立即收到 showEvent。
        if enabled:
            self._reset_inline_on_reopen()
        elif self.isHidden():
            self._hidden_by_self_or_ancestor_explicit_hide = True
        try:
            # 整窗模式 paintEvent 自绘整块不透明底色：标 opaque 省掉 Qt 的背景擦除
            self.setAttribute(Qt.WA_OpaquePaintEvent, enabled)
        except RuntimeError:
            pass  # __new__ 桩 / 对象销毁中
        try:
            self._apply_fullwindow_mode(enabled)
        except RuntimeError:
            pass  # __new__ 桩 / 对象销毁中

    def _apply_fullwindow_mode(self, enabled: bool) -> None:
        from ....utils.design_tokens import set_style_sheet_if_changed

        layout = self.layout()
        body_layout = self.__dict__.get("_body_layout")
        nav_outer = self.__dict__.get("_nav_outer_layout")
        bar_layout = self.__dict__.get("_bar_layout")
        scroll_area = self.__dict__.get("scroll_area")
        nav_frame = self.__dict__.get("_nav_frame")
        nav_title = self.__dict__.get("_nav_title")
        nav_back = self.__dict__.get("_nav_back_btn")
        page_title = self.__dict__.get("_page_title")
        header_widgets = [
            w
            for w in (
                self.__dict__.get("icon_label"),
                self.__dict__.get("title_label"),
                self.__dict__.get("close_btn"),
            )
            if w is not None
        ]
        if enabled:
            if "_fullwindow_snapshot" not in self.__dict__:
                self._fullwindow_snapshot = {
                    "main_margins": layout.contentsMargins() if layout is not None else None,
                    "main_spacing": layout.spacing() if layout is not None else None,
                    "body_margins": body_layout.contentsMargins() if body_layout is not None else None,
                    "body_spacing": body_layout.spacing() if body_layout is not None else None,
                    "nav_margins": nav_outer.contentsMargins() if nav_outer is not None else None,
                    "bar_margins": bar_layout.contentsMargins() if bar_layout is not None else None,
                    "header_hidden": [(w, w.isHidden()) for w in header_widgets],
                    "scroll_frame": scroll_area.frameShape() if scroll_area is not None else None,
                    "scroll_vpolicy": scroll_area.verticalScrollBarPolicy() if scroll_area is not None else None,
                }
            for w in header_widgets:
                w.setVisible(False)
            if layout is not None:
                layout.setContentsMargins(0, 0, 0, 0)
                layout.setSpacing(0)
            if body_layout is not None:
                body_layout.setContentsMargins(0, 0, 0, 0)
                body_layout.setSpacing(0)
            if nav_outer is not None:
                # 顶部给窗口标题栏/交通灯留位，底部放返回按钮
                nav_outer.setContentsMargins(10, 46, 10, 12)
            if bar_layout is not None:
                bar_layout.setContentsMargins(22, 14, 22, 10)
            if scroll_area is not None:
                scroll_area.setFrameShape(QFrame.NoFrame)
                scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            if nav_title is not None:
                nav_title.setVisible(True)
            if nav_back is not None:
                nav_back.setVisible(True)
            back = self.__dict__.get("_back_btn")
            if back is not None:
                back.setVisible(False)
        else:
            snapshot = self.__dict__.pop("_fullwindow_snapshot", None) or {}
            for w, was_hidden in snapshot.get("header_hidden", []):
                try:
                    w.setVisible(not was_hidden)
                except RuntimeError:
                    pass
            if layout is not None and snapshot.get("main_margins") is not None:
                layout.setContentsMargins(snapshot["main_margins"])
                if snapshot.get("main_spacing") is not None:
                    layout.setSpacing(snapshot["main_spacing"])
            if body_layout is not None and snapshot.get("body_margins") is not None:
                body_layout.setContentsMargins(snapshot["body_margins"])
                if snapshot.get("body_spacing") is not None:
                    body_layout.setSpacing(snapshot["body_spacing"])
            if nav_outer is not None and snapshot.get("nav_margins") is not None:
                nav_outer.setContentsMargins(snapshot["nav_margins"])
            if bar_layout is not None and snapshot.get("bar_margins") is not None:
                bar_layout.setContentsMargins(snapshot["bar_margins"])
            if scroll_area is not None:
                if snapshot.get("scroll_frame") is not None:
                    scroll_area.setFrameShape(snapshot["scroll_frame"])
                if snapshot.get("scroll_vpolicy") is not None:
                    scroll_area.setVerticalScrollBarPolicy(snapshot["scroll_vpolicy"])
            if nav_title is not None:
                nav_title.setVisible(False)
            if nav_back is not None:
                nav_back.setVisible(False)
        if nav_frame is not None:
            set_style_sheet_if_changed(nav_frame, self._nav_frame_style())
        if page_title is not None:
            set_style_sheet_if_changed(page_title, self._page_title_style(enabled))
        if nav_frame is not None:
            widest = max(
                (btn.sizeHint().width() for btn in self.__dict__.get("_nav_buttons", {}).values()),
                default=150,
            )
            width = self._nav_target_width(widest)
            self._nav_full_width = width
            nav_frame.setFixedWidth(width)
        self._refresh_nav_back_icon()
        self._update_content_height_lock()
        self._sync_page_column_width()
        self._apply_fullwidth_mode(self.__dict__.get("_current_tab", "personal"))
        if enabled:
            lock = self.__dict__.get("_content_height_lock")
            if lock is not None:
                QTimer.singleShot(0, lock._apply)

    def _on_fullwindow_back_clicked(self) -> None:
        if self.__dict__.get("_fullwindow_mode", False):
            back = getattr(self.parentWidget(), "request_settings_back", self._on_close)
            back()

    def _update_content_height_lock(self, full_tab_lock: bool = False) -> None:
        lock = self.__dict__.get("_content_height_lock")
        if lock is None:
            return
        want = bool(self.__dict__.get("_fullwindow_mode", False)) or bool(full_tab_lock)
        if want:
            lock.enable()
        else:
            lock.disable()

    def _apply_fullwidth_mode(self, tab_id: str) -> None:
        """按当前页收起/恢复左导航、顶部条与返回按钮

        收起带滑动动画；展开时若导航本来就开着由幂等守卫拦截，不重放。
        属性访问包 RuntimeError：__new__ 桩（测试 fixture）的 QObject 未初始化，
        读未定义属性抛 RuntimeError 而非 AttributeError，getattr 默认值救不了。
        """
        full = self._is_fullwidth_tab(tab_id) and not self.__dict__.get("_fullwindow_mode", False)
        try:
            page = self.__dict__.get("pluginSettingsPage")
            bar = self.__dict__.get("_page_bar")
            if full and page is not None:
                # 顶部条搬进左栏：右栏详情头部与「插件设置」标题同一行、都顶到顶
                adopt = getattr(page, "adopt_page_header", None)
                if adopt is not None:
                    adopt(self._back_btn, self._page_title)
                    if bar is not None:
                        bar.setVisible(False)
                page.set_list_visible(True)
            else:
                self._release_page_bar()
                # 整窗模式左侧导航常驻，插件页保留自己的列表栏做两栏浏览
                if self.__dict__.get("_fullwindow_mode", False) and page is not None:
                    page.set_list_visible(True)
            self._update_content_height_lock(bool(full and page is not None))
            self._set_nav_collapsed(full, animate=full)
            back = getattr(self, "_back_btn", None)
            if back is not None:
                back.setVisible(full)
                if isinstance(back, QToolButton):
                    back.setText("显示设置导航")
        except RuntimeError:
            pass  # __new__ 桩：跳过视觉同步

    def _release_page_bar(self) -> None:
        """把顶部条控件从插件页左栏搬回自己的容器（幂等，非插件页时需要）"""
        page = self.__dict__.get("pluginSettingsPage")
        release = getattr(page, "release_page_header", None)
        if release is None or not release():
            return
        bar_layout = self.__dict__.get("_bar_layout")
        bar = self.__dict__.get("_page_bar")
        if bar_layout is not None:
            bar_layout.addWidget(self._back_btn, 0)
            bar_layout.addWidget(self._page_title, 1)
        self._page_title.setVisible(True)
        if bar is not None:
            bar.setVisible(True)

    def _toggle_plugin_navigation(self):
        if self.pluginSettingsPage is not None and self.pluginSettingsPage.list_hidden():
            self._apply_fullwidth_mode("plugins")
        else:
            self._exit_fullwidth_mode()

    def _exit_fullwidth_mode(self) -> None:
        """恢复导航并保留当前插件表单。"""
        try:
            if self.__dict__.get("_fullwindow_mode", False):
                return
            current = getattr(self, "_current_tab", None)
            self._release_page_bar()
            self._set_nav_collapsed(False, animate=current == "plugins")
            back = getattr(self, "_back_btn", None)
            if back is not None:
                page = self.__dict__.get("pluginSettingsPage")
                if page is not None:
                    page.set_list_visible(False)
                    back.setText("选择插件")
                else:
                    back.setVisible(False)
        except RuntimeError:
            pass  # __new__ 桩：跳过视觉同步

    def _set_nav_collapsed(self, collapsed: bool, animate: bool = True) -> None:
        """左导航收起/展开：maximumWidth 滑动动画；降级或 animate=False 时直接显隐

        收起：min 置 0 后动画 max 当前宽→0，结束 hide 并把宽度恢复正常值
        （下次展开起点干净）；展开反向。连点由 stop() 旧动画防护。
        """
        try:
            nav = getattr(self, "_nav_frame", None)
            if nav is None:
                return
            full_w = getattr(self, "_nav_full_width", 0) or nav.width() or 160
            anim = getattr(self, "_nav_anim", None)
            target = 0 if collapsed else full_w
            # 隐藏的设置卡可能由搜索或插件先行切页。此时直接落到目标宽度，
            # 不给尚未显示、随时可能销毁的窗口挂动画回调。
            parent = nav.parentWidget()
            if not animate or (parent is not None and not parent.isVisible()) or not Animations.motion_enabled():
                if anim is not None:
                    anim.stop()
                nav.setFixedWidth(full_w)
                nav.setVisible(not collapsed)
                return
            if anim is not None and anim.state() == QPropertyAnimation.Running:
                if anim.endValue() == target:
                    return
                anim.stop()
            elif collapsed == nav.isHidden():
                return
            start = 0 if nav.isHidden() else nav.width()
            nav.setMinimumWidth(0)
            nav.setMaximumWidth(start)
            nav.show()
            if anim is None:
                anim = QPropertyAnimation(nav, b"maximumWidth", nav)
                self._nav_anim = anim

                def finish():
                    if anim.endValue() == 0:
                        nav.hide()
                    nav.setFixedWidth(self._nav_full_width)

                anim.finished.connect(finish)
            anim.setDuration(max(1, round(Animations.NORMAL_MS * abs(target - start) / full_w)))
            anim.setStartValue(start)
            anim.setEndValue(target)
            anim.setEasingCurve(Animations.EASE_EXIT if collapsed else Animations.EASE_ENTER)
            anim.start()
        except RuntimeError:
            pass  # __new__ 桩：跳过动画

    def _sync_plugin_nav_visibility(self) -> bool:
        """同步「插件」导航项与分区显隐：有插件就显示

        判定从「有无注册设置卡」改为「有无插件」：插件全部没有 config_schema 时
        仍要能查看它们的权限与关于，导航不能整块消失。
        """
        try:
            from ....dependencies import plugin_catalog

            pm = plugin_catalog
            plugins = pm.list_plugins() if pm.is_initialized() else []
        except Exception:
            plugins = []
        if self.__dict__.get("_nav_plugins") != plugins:
            self._nav_plugin_index = None
        self._nav_plugins = plugins
        has_plugins = bool(self._nav_plugins)
        # 容器懒建：未进插件页时 _plugin_cards_widget 为 None，只同步导航显隐
        widget = getattr(self, "_plugin_cards_widget", None)
        if widget is not None:
            widget.setVisible(has_plugins)
        try:
            self._has_plugins = has_plugins
            self._filter_nav()
        except Exception:
            pass
        return has_plugins

    def _sync_plugin_tabs(self):
        """同步插件注册的独立设置大 tab（register_settings_tab）：导航 + 分页增删

        只查注册清单不实例化页面（懒构造在 _ensure_page_ready / _build_plugin_tab_page）。
        tab_key 用 "tab:{plugin_name}:{tab_id}" 命名空间，不可能与静态 tab_id 冲突；
        新增按钮固定插在「插件」导航项之后（顺序随 priority 降序）。移除 tab 时销毁
        按钮与分页，当前停留页被移除则切回「插件」页。幂等：清单未变时零操作。
        """
        try:
            infos = self._plugin_tab_infos
        except RuntimeError:
            return  # __new__ 桩（测试 fixture）未初始化 QObject：跳过同步
        try:
            from ....ui_plugin_registry import UIPluginRegistry

            tabs = UIPluginRegistry.get_instance().get_settings_tabs()
        except Exception:  # noqa: BLE001 - 注册表不可用时不拖垮设置页
            tabs = []
        desired = {f"tab:{t.plugin_name}:{t.tab_id}": t for t in tabs}
        if desired == infos:
            return

        # ── 移除消失的 tab ──
        removed_current = False
        # 热重载可能保留相同的 key，但原页面已属于旧的能力作用域。
        for key in [k for k in infos if desired.get(k) != infos[k]]:
            infos.pop(key, None)
            self._plugin_tab_pages.pop(key, None)
            self._page_ready.discard(key)
            btn = self._nav_buttons.pop(key, None)
            # __dict__ 直取：__new__ 桩未初始化 QObject，getattr 会抛 RuntimeError
            order = self.__dict__.get("_nav_order")
            if order is not None and key in order:
                order.remove(key)
            if btn is not None:
                nav_layout = getattr(self, "_nav_body_layout", None)
                if nav_layout is not None:
                    nav_layout.removeWidget(btn)
                btn.deleteLater()
            page = self._page_widgets.pop(key, None)
            self._page_layouts.pop(key, None)
            if page is not None:
                self._pages_stack.removeWidget(page)
                page.deleteLater()
            if self._current_tab == key:
                removed_current = True
        if removed_current:
            self._current_tab = "plugins"
            fallback = self._page_widgets.get("plugins")
            if fallback is not None:
                self._pages_stack.setCurrentWidget(fallback)
            self._update_nav_styles()
            self._apply_fullwidth_mode("plugins")

        # ── 新增出现的 tab ──
        nav_layout = getattr(self, "_nav_body_layout", None)
        anchor = self._nav_buttons.get("plugins")
        insert_at = nav_layout.indexOf(anchor) + 1 if nav_layout is not None and anchor is not None else None
        for idx, (key, info) in enumerate(desired.items()):
            if key in infos:
                continue
            infos[key] = info
            btn = _SettingsNavButton(self._nav_frame)
            btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            btn.setIcon(self._resolve_plugin_tab_icon(info))
            btn.setIconSize(QSize(18, 18))
            btn.setText(info.title)
            btn.setFixedHeight(36)
            # 与 _build_side_nav 一致：高度固定、宽度铺满导航整行
            btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setObjectName("settingsNavBtn")
            btn.setProperty("active", "false")
            btn.clicked.connect(lambda _checked=False, tid=key: self._set_active_page(tid))
            self._nav_buttons[key] = btn
            # __dict__ 直取：__new__ 桩未初始化 QObject，getattr 会抛 RuntimeError
            order = self.__dict__.get("_nav_order")
            if order is not None:
                order.append(key)
            if insert_at is not None and nav_layout is not None:
                nav_layout.insertWidget(insert_at + idx, btn)
        # 导航宽度按最长项自适应（上限与 _build_side_nav 一致）
        nav_frame = getattr(self, "_nav_frame", None)
        if nav_frame is not None and self._nav_buttons:
            widest = max(b.sizeHint().width() for b in self._nav_buttons.values())
            nav_frame.setFixedWidth(self._nav_target_width(widest))
            self._nav_full_width = nav_frame.width()
        if "_nav_search" in self.__dict__:
            self._filter_nav()

    def _build_plugin_tab_page(self, tab_key: str):
        """首次进入插件大 tab 时实例化页面（懒构造；失败不标 ready 由 _ensure_page_ready 重试）"""
        info = self._plugin_tab_infos.get(tab_key)
        layout = self._page_layouts.get(tab_key)
        if info is None or layout is None:
            return
        if tab_key in self._plugin_tab_pages:
            return
        try:
            widget = info.widget_class(parent=self)
        except Exception:
            # 预热、切页和手动重试可能反复失败，复用同一提示，错误细节只记日志。
            if not layout.count():
                from ....qt.controls import BodyLabel, CaptionLabel, PushButton

                panel = QWidget()
                box = QVBoxLayout(panel)
                box.setContentsMargins(16, 36, 16, 16)
                box.setSpacing(10)
                box.addWidget(BodyLabel("插件设置暂时无法打开"), 0, Qt.AlignHCenter)
                detail = CaptionLabel("请重试。如果仍无法打开，请在「插件设置」中查看插件的运行状态。")
                detail.setWordWrap(True)
                detail.setAlignment(Qt.AlignCenter)
                box.addWidget(detail)
                retry = PushButton("重新加载")
                retry.clicked.connect(lambda: self._ensure_page_ready(tab_key))
                box.addWidget(retry, 0, Qt.AlignHCenter)
                box.addStretch(1)
                layout.addWidget(panel)
            raise
        # 此布局在首次构造成功前只可能包含上次失败留下的提示。
        if layout.count():
            panel = layout.takeAt(0).widget()
            panel.hide()
            panel.deleteLater()
        self._plugin_tab_pages[tab_key] = widget
        # 编辑器等自行管理滚动的页面可占满高度，普通表单仍贴顶。
        if info.metadata.get("fill_height"):
            layout.addWidget(widget, 1)
        else:
            layout.addWidget(widget)
            layout.addStretch(1)

    def _ensure_page_ready(self, tab_id: str, *, preferred_plugin: str = ""):
        """分页首次进入时的一次性准备：把「只有这页才需要的重活」从打开设置挪走

        首开设置卡的成本里，非首屏页的一次性准备占了七成以上（Hooks 页的
        HookManager 注入 + 全量重渲染、工具/智能体页的组件清单首次构建、插件
        设置页的插件卡实例化）。用户可能整场会话都不点开这些页，却要在点开
        设置的那一刻同步付完 —— 这就是"点设置要卡 1~2 秒"的主体。

        改为按页延迟 + 只做一次：进入该页时才付，付完即止。
        """
        # 等待预热期间插件可能已卸载，不能为失效导航重建滚动区。
        if tab_id in self._page_ready or tab_id not in self._nav_buttons:
            return
        try:
            self._ensure_page_container(tab_id)
            builder = self._LAZY_PAGE_BUILDERS.get(tab_id)
            if builder is not None:
                getattr(self, builder)()
            # 内容刷新：懒建卡在该卡存在后才能同步
            if tab_id == "plugins":
                self.rebuild_plugin_cards(force=True, preferred_plugin=preferred_plugin)
            elif tab_id.startswith("tab:"):
                self._build_plugin_tab_page(tab_id)
            # 建完后统一对齐当前全局外观（字号/主题刷新只覆盖已存在控件）
            self._apply_appearance_to_page(tab_id)
        except Exception as e:
            # 失败不标记 ready：否则该页内容会永久为空且不再重试
            logger.warning(f"[LLMSettingsCard] {tab_id} 页首次准备失败: {e}")
            return
        self._page_ready.add(tab_id)

    def _expand_page_cards(self, tab_id: str):
        """进入分页时展开页内可展开卡片：进页即见列表，无需再点一次标题栏"""
        first_visit = tab_id not in self._page_ready
        self._ensure_page_ready(tab_id)
        page_widget = self.__dict__.get("_plugin_tab_pages", {}).get(tab_id)
        if page_widget is not None:
            from ....utils.theme_style import ensure_theme_fresh

            ensure_theme_fresh(page_widget)
        layout = self._page_layouts.get(tab_id)
        if layout is None:
            return
        for i in range(layout.count()):
            item = layout.itemAt(i)
            card = item.widget() if item is not None else None
            if card is None or not hasattr(card, "toggleExpand"):
                continue
            # 标记 _skip_auto_expand 的卡（如主题音乐歌单）默认保持收起
            if getattr(card, "_skip_auto_expand", False):
                continue
            try:
                # ExpandSettingCard 的展开状态属性是 isExpand
                if not getattr(card, "isExpand", False):
                    # ★ 同一 tick 内「刚填完内容就展开」必须先让 QScrollArea 定尺：
                    # ExpandSettingCard.setExpand(True) 内部拿
                    # `verticalScrollBar().setValue(h)` 驱动高度动画，而
                    # scrollWidget 尚未按新内容重算高度时 scrollbar.maximum 还是
                    # 旧值 → setValue 被钳制 → valueChanged 不触发 →
                    # setFixedHeight 永远不落地，表现为「列表已展开但内容看不见」。
                    # 内容填充挪到首次进页（_ensure_page_ready）后，刷新与展开
                    # 落在同一 tick，这个前置条件不再自动成立，故显式定尺。
                    inner = card.widget() if hasattr(card, "widget") else None
                    if inner is not None and inner.sizeHint().height() > inner.height():
                        inner.adjustSize()
                    card.toggleExpand()
            except Exception as e:
                logger.warning(f"[LLMSettingsCard] {tab_id} 页卡片展开失败: {e}")
        page = self._page_widgets.get(tab_id)
        if isinstance(page, QScrollArea) and first_visit:
            # 仅首次进页归零；切回保留原滚动位置（网页区块 resume 时自己恢复）
            page.verticalScrollBar().setValue(0)

    def _update_nav_styles(self):
        """切换时只更新新旧按钮。字号或字体变化时才同步面板样式。"""
        if self.__dict__.get("_nav_qss_dirty", False):
            self._nav_qss_dirty = False
            nav = self.__dict__.get("_nav_frame")
            if nav is not None:
                from ....utils.design_tokens import set_style_sheet_if_changed

                set_style_sheet_if_changed(nav, self._nav_frame_style())
        prev = self.__dict__.get("_styled_tab")
        cur = self.__dict__.get("_current_tab")
        if prev == cur:
            return
        self._styled_tab = cur
        if "_render_status" in self.__dict__:
            self._render_status.hide()
        if "_page_title" in self.__dict__ and cur in self._nav_buttons:
            self._page_title.setText(self._nav_buttons[cur].text())
        for tab_id in (prev, cur):
            btn = self._nav_buttons.get(tab_id) if tab_id else None
            if btn is None:
                continue
            want = "true" if tab_id == cur else "false"
            if btn.property("active") == want:
                continue
            btn.setProperty("active", want)
            if isinstance(btn, _SettingsNavButton):
                btn.set_active(tab_id == cur)
            else:
                btn.update()

    @staticmethod
    def _nav_search_style() -> str:
        return f"""
            SearchLineEdit {{
                {get_font_family_css()} {font_size_css(12)}
                color: {Colors.TEXT_PRIMARY};
                background: {Colors.HOVER_BG};
                border: 1px solid {Colors.BORDER};
                border-radius: 9px;
                padding: 4px 8px;
            }}
            SearchLineEdit:focus {{ border-color: {Colors.TEXT_ACCENT}; }}
        """

    def _nav_frame_style(self) -> str:
        """导航栏静态样式。普通项和动态插件项共用同一套字体和留白。"""
        return f"""
            QFrame#settingsSideNav {{
                background: transparent;
                border-right: 1px solid {Colors.DIVIDER_COLOR};
            }}
            QLabel#settingsNavTitle {{
                color: {Colors.TEXT_PRIMARY};
                {font_size_css(16)}
                font-weight: 600;
                padding: 0 4px;
                background: transparent;
                {get_font_family_css()}
            }}
            {self._nav_back_btn_style()}
            {self._nav_btn_style()}
        """

    @staticmethod
    def _nav_back_btn_style() -> str:
        return f"""
            QToolButton#settingsNavBackBtn {{
                color: {Colors.TEXT_ACCENT};
                {font_size_css(13)}
                font-weight: 600;
                padding: 0 11px;
                border: 1px solid {Colors.BORDER_ACCENT};
                border-radius: 9px;
                text-align: left;
                background-color: {Colors.CARD_BG_SOLID};
                {get_font_family_css()}
            }}
            QToolButton#settingsNavBackBtn:hover {{
                background-color: {Colors.HOVER_BG};
                border-color: {Colors.TEXT_ACCENT};
            }}
            QToolButton#settingsNavBackBtn:focus {{
                outline: none;
            }}
        """

    @staticmethod
    def _accent_tinted_icon(icon) -> QIcon:
        """返回按钮图标染成主题强调色（QSS color 不影响 AppIcon 绘制色）。"""
        from PyQt5.QtGui import QImage, QPixmap

        color = qcolor_from_token(Colors.TEXT_ACCENT)
        out = QIcon()
        for size in (16, 32, 48):
            pm = icon.pixmap(size, size)
            if pm.isNull():
                continue
            img = pm.toImage().convertToFormat(QImage.Format_ARGB32)
            painter = QPainter(img)
            painter.setCompositionMode(QPainter.CompositionMode_SourceIn)
            painter.fillRect(img.rect(), color)
            painter.end()
            out.addPixmap(QPixmap.fromImage(img))
        return out

    def _refresh_nav_back_icon(self) -> None:
        btn = self.__dict__.get("_nav_back_btn")
        if btn is None:
            return
        try:
            btn.setIcon(self._accent_tinted_icon(AppIcon.RETURN.qicon()))
        except RuntimeError:
            pass

    @staticmethod
    def _back_btn_style() -> str:
        """全宽页顶部返回按钮：与导航项同一视觉语言（次要色，hover 提亮）"""
        return f"""
            QToolButton {{
                color: {Colors.TEXT_SECONDARY};
                {font_size_css(13)}
                padding: 0 10px;
                border: none;
                border-radius: 6px;
                background-color: transparent;
                {get_font_family_css()}
            }}
            QToolButton:hover {{
                color: {Colors.TEXT_PRIMARY};
                background-color: {Colors.TAB_HOVER_BG};
            }}
            QToolButton:focus {{
                outline: none;
            }}
        """

    @staticmethod
    def _page_title_style(fullwindow: bool = False) -> str:
        """页标题字号：比原先收缩一档，仍保持页内最高层级"""
        size = 17 if fullwindow else 15
        weight = 700 if fullwindow else 600
        return f"color: {Colors.TEXT_PRIMARY}; {get_font_family_css()} {font_size_css(size)} font-weight: {weight};"

    @staticmethod
    def _nav_group_style() -> str:
        return f"""
            QLabel {{
                color: {Colors.TEXT_SECONDARY};
                {font_size_css(11)}
                font-weight: bold;
                padding: 14px 10px 4px;
                background: transparent;
                {get_font_family_css()}
            }}
        """

    @staticmethod
    def _nav_btn_style() -> str:
        return f"""
            QToolButton#settingsNavBtn {{
                color: {Colors.TEXT_PRIMARY};
                {font_size_css(13)}
                padding: 0 10px;
                border: none;
                border-radius: 9px;
                text-align: left;
                background-color: transparent;
                outline: none;
                {get_font_family_css()}
            }}
        """

    @staticmethod
    def _ancestor_scroll_area(widget):
        """向上查找最近的祖先 QScrollArea（分页改造后卡片在页内滚动区中）"""
        p = widget.parentWidget()
        while p is not None:
            if isinstance(p, QScrollArea):
                return p
            p = p.parentWidget()
        return None

    def refresh_style(self):
        """主题刷新：基类样式 + 左侧导航按钮 + 页滚动条"""
        from ....utils.design_tokens import set_style_sheet_if_changed
        from ....utils.theme_refresh import ThemeRefreshCoordinator as _TRC

        _TRC.timer_start("llm_super")
        super().refresh_style()
        _TRC.timer_end("llm_super")
        _TRC.timer_start("llm_nav")
        if self._nav_frame is not None:
            set_style_sheet_if_changed(self._nav_frame, self._nav_frame_style())
        set_style_sheet_if_changed(
            self.title_label,
            f"color: {Colors.TEXT_PRIMARY}; {get_font_family_css()} {font_size_css(16)} font-weight: 600;",
        )
        if hasattr(self, "_nav_buttons"):
            self._update_nav_styles()
            self._refresh_plugin_tab_icons()
            set_style_sheet_if_changed(self._nav_search, self._nav_search_style())
            if self._search_results is not None:
                self._search_results.refresh_style()
        _back_btn = getattr(self, "_back_btn", None)
        if "_page_title" in self.__dict__:
            set_style_sheet_if_changed(
                self._page_title,
                self._page_title_style(bool(self.__dict__.get("_fullwindow_mode", False))),
            )
        if _back_btn is not None:
            set_style_sheet_if_changed(_back_btn, self._back_btn_style())
        self._refresh_nav_back_icon()
        _nav_group_css = self._nav_group_style()
        for label in getattr(self, "_nav_group_labels", []):
            set_style_sheet_if_changed(label, _nav_group_css)
        for label in getattr(self, "_common_sections", []):
            set_style_sheet_if_changed(label, _nav_group_css)
        _TRC.timer_end("llm_nav")
        # [PERF] 只刷滚动条控件自身：对 QScrollArea setStyleSheet 会 repolish
        # 整页子树（每页 1400+ 控件），而主题变化只影响滚动条颜色。
        _TRC.timer_start("llm_sb")
        try:
            from ....utils.design_tokens import get_unified_scrollbar_style

            sb_style = get_unified_scrollbar_style(8)
            for page in (self.__dict__.get("_nav_scroll"), *getattr(self, "_page_widgets", {}).values()):
                if not isinstance(page, QScrollArea):
                    continue
                self._apply_page_surface(page)
                for sb in (page.verticalScrollBar(), page.horizontalScrollBar()):
                    if sb is not None:
                        set_style_sheet_if_changed(sb, sb_style)
        except Exception:
            pass
        _TRC.timer_end("llm_sb")
        from ....utils.theme_style import refresh_page_theme

        self.personalInfoPage.refresh_style()
        self.secretModeCard.refresh_style()
        for widget in self.__dict__.get("_plugin_tab_pages", {}).values():
            refresh_page_theme(widget)
        # 插件页是自定义行控件（非 SettingCard/SystemCardFrame），不在上面两条
        # 刷新路径的 findChildren 范围内，单独刷一次行样式（选中/hover 用主题色）
        try:
            page = getattr(self, "pluginSettingsPage", None)
            if page is not None:
                page.refresh_style()
        except Exception:
            pass
        # Servo 渲染的设置区块不吃 Qt 样式级联，显式推一次主题变量
        from .web_settings_page import SettingsWebPage
        for web_page in self.findChildren(SettingsWebPage):
            try:
                web_page.refresh_style()
            except Exception as e:  # noqa: BLE001 - 视图已销毁/进程重启中
                logger.warning(f"[LLMSettingsCard] Web 区块刷新失败: {e}")

    def _on_close(self):
        self.setVisible(False)
        self.closed.emit()

    def _on_light_mode_changed(self, is_light: bool):
        """生效深浅变化（模式切档 / 自动跟随系统 / 外部同步）

        主题与生效深浅的对齐收在 plugins.qt_frontend.utils.theme_mode.apply_light：只在当前
        主题深浅与目标不符时才切默认主题，不再无条件把用户手选的主题打回默认。
        """
        from ....utils.theme_mode import is_sync_applying

        if is_sync_applying():
            # 云端配置写回循环中途的衍生信号：此刻 ThemeStyle/ThemeMode 可能
            # 还是旧值，此处插手会 apply_light(save=True) 把半同步态落盘成
            # 「浅色模式+深色主题」矛盾文件（曾致同步后主题被闪回本地旧主题）。
            # 深浅对齐由 _reload_settings_on_main_thread 末尾的统一 apply_light 兜底。
            return
        apply_light(is_light)
        # 主题集按新模式过滤：换一批色块
        self._sync_appearance_theme(refresh_swatches=True)
        # 触发全量刷新
        self._on_config_changed()

    def _on_config_changed(self, sender=None):
        """外观/模型相关设置变更 — 需要全量刷新"""
        # 失效字体/字号缓存，让后续渲染读取新配置
        invalidate_font_cache()
        invalidate_font_family_css_cache()

        # 检测变更类型，传递给主窗口按需刷新
        if sender is self.cfg.ui_theme_style:
            LLMSettingsCard._last_change_type = "theme"
        elif sender in (self.cfg.ui_light_mode, self.cfg.ui_theme_mode):
            # 深浅 / 外观模式切档 → 实质是换主题
            LLMSettingsCard._last_change_type = "theme"
        elif sender in (self.cfg.llm_font_family, self.cfg.ui_font_family):
            LLMSettingsCard._last_change_type = "font_family"
        elif sender is self.cfg.ui_font_size:
            LLMSettingsCard._last_change_type = "font_size"
        elif sender is self.cfg.ui_chat_width:
            # 只改对话区限宽，不涉及字体/主题缓存失效
            LLMSettingsCard._last_change_type = "chat_width"
        else:
            LLMSettingsCard._last_change_type = None  # 未知类型，全量刷新

        # 局部缓存判断标志：emit 后 OpenAIChatToolWindow._on_settings_config_changed
        # 会同步把 _last_change_type 清零（批量刷新用），那时再读就拿不到了
        needs_nav_rebuild = LLMSettingsCard._last_change_type in ("font_size", "font_family")
        self.configChanged.emit()
        # 所有配置控件在变更时已即时保存，这里只负责刷新运行时外观

        # 字体/字号变更 → 即时重建左侧导航按钮 QSS
        # （按钮样式串内嵌 font_size_css/get_font_family_css，旧 QSS 会压制
        #   apply_font_size_to_widget 的 setFont；不重建则切 tab 前字体不生效）
        if needs_nav_rebuild:
            try:
                # 按钮 QSS 唯一真源在父容器（见 _nav_frame_style）：置脏后由
                # _update_nav_styles 重设一次，字号/字族才能即时生效
                self._nav_qss_dirty = True
                self._update_nav_styles()
            except Exception:
                pass
            # 插件设置页字号跟随：标签/表单 QSS 烧死字号，靠切插件重建才吃到
            # 新值的旧路径覆盖不了已显示的详情页，这里显式刷
            try:
                page = getattr(self, "pluginSettingsPage", None)
                if page is not None:
                    page.refresh_style()
            except RuntimeError:
                pass  # __new__ 桩（测试 fixture）无真实页面

    def appearance_cards(self):
        """只枚举已构建的设置卡，实时切换与隐藏后重开共用。"""
        from .security_center_card import SecurityCenterCard

        for card in self.findChildren((SettingCard, ExpandSettingCard, SecurityCenterCard)):
            if hasattr(card, "refresh_style"):
                yield card

    def _refresh_appearance_from_config(self):
        """根据当前配置刷新外观样式

        Colors.refresh() 由 self.refresh_style() 内部第一行调用，
        此处不重复调用。
        """
        # 刷新字体大小
        actual_size = get_ui_font_size()
        apply_font_size_to_widget(self, actual_size)

        if hasattr(self, "refresh_style"):
            self.refresh_style()

        # ── 合并刷新：一次 findChildren(SystemCardFrame) 覆盖所有 SystemCardFrame 子类 ──
        # BaseSettingsCard 继承自 SystemCardFrame，已在遍历中，无需第二遍 findChildren
        for frame in self.findChildren(SystemCardFrame):
            if hasattr(frame, "refresh_style"):
                frame.refresh_style()
        for card in self.appearance_cards():
            card.refresh_style()
        # ── SettingCard 图标大小（单次 findChildren） ──
        icon_sz = scale_icon_size(16)
        for card in self.findChildren(SettingCard):
            card.setIconSize(icon_sz, icon_sz)
        # ── 分隔标签（Colors 已在上游 refresh_style 链中刷新） ──
        self._refresh_sep_labels()

    def _refresh_sep_labels(self):
        """分隔标签已随左侧导航改造移除，保留空实现兼容外部调用

        （main_widget 主题刷新链路 hasattr 检查本方法）
        """

    def refresh_theme_options(self):
        """热更新后刷新主题选项（外部由 _on_plugin_hot_reload 调用）"""
        try:
            self._sync_appearance_theme(refresh_swatches=True)
        except Exception as e:
            logger.warning(f"[ThemeStyleCard] 主题选项刷新失败: {e}")

    def _on_motion_override_changed(self, checked: bool) -> None:
        """动效覆盖切换 → 丢弃系统偏好探测缓存

        配置值本身实时生效，清缓存是为了让「关闭覆盖」时重新读一次系统
        开关（用户可能在运行期动过系统设置），而不是沿用启动时的旧值。
        """
        Animations.refresh_reduce_motion()

    def _on_music_volume_changed(self, value: int) -> None:
        """主题音乐音量滑块 → 播放器（value 为 0~100）"""
        try:
            from ...theme_music_player import ThemeMusicPlayer

            ThemeMusicPlayer.instance().set_volume(value / 100.0)
        except Exception:
            pass

    def _sync_appearance_theme(self, *, refresh_swatches: bool = False) -> None:
        """同模式切换保留预览图，只有深浅或主题来源变化才重新收集色块。"""
        if "appearance" not in self._page_ready:
            return
        page = getattr(self, "appearanceWebSection", None)
        if page is None:
            return
        page.set_writers(self._appearance_writers())
        page.update_theme_sections(
            options=self._theme_swatch_options() if refresh_swatches else None,
            music=self._music_section(),
        )
        if refresh_swatches and "_theme_previews" in self.__dict__:
            self._theme_previews.replace(self._pending_previews)

    def _on_toggled(self, enabled: bool):
        """仅用户操作允许请求提权，取消时交给通用页恢复原值。"""
        if LLMSettingsCard._autostart_toggling:
            raise startup_manager.AutoStartCancelled()
        LLMSettingsCard._autostart_toggling = True
        try:
            expected = startup_manager.build_startup_command() if enabled else None
            if startup_manager.get_registered_command() == expected:
                return
            startup_manager.request_auto_start_update(enabled)
            if startup_manager.get_registered_command() != expected:
                raise RuntimeError("未能确认开机自启状态，请检查系统启动项。")
        finally:
            LLMSettingsCard._autostart_toggling = False

    def _on_llm_api_enabled_changed(self, enabled):
        from ....dependencies import local_service

        if enabled:
            if not local_service.is_service_running():
                service = local_service.get_llm_api_service()
                service.port = self.cfg.llm_api_port.value
                service.start(background=True)
        else:
            if local_service.is_service_running():
                local_service.stop_llm_api_service()

    def _on_llm_api_port_changed(self, port):
        from ....dependencies import local_service

        if self.cfg.llm_api_enabled.value and local_service.is_service_running():
            local_service.stop_llm_api_service()
            service = local_service.get_llm_api_service()
            service.port = port
            service.start(background=True)
        if hasattr(self, "llmApiEnabledCard"):
            self.llmApiEnabledCard.setContent(f"http://localhost:{port}/docs")

    def _on_lock_remote_toggled(self, enabled: bool):
        """只保持唤醒，切换设置时不主动锁屏。"""
        from ....dependencies import lock_screen_remote

        mgr = lock_screen_remote.get_lock_screen_remote_manager()
        if enabled:
            if not mgr.enable(lock_now=False, keep_display_on=True)["enabled"]:
                raise RuntimeError("系统未接受保持唤醒请求，请检查电源设置。")
        else:
            mgr.disable()

    def paintEvent(self, event):  # noqa: N802
        if self.__dict__.get("_fullwindow_mode", False):
            from ....utils.design_tokens import _rgba_to_qcolor

            painter = QPainter(self)
            painter.fillRect(self.rect(), _rgba_to_qcolor(Colors.CONTENT_BG))
            return
        super().paintEvent(event)

    def _reset_inline_on_reopen(self) -> None:
        """只在真正关闭后重开时退出供应商表单，工作台临时遮挡时保留编辑状态。"""
        if not self.__dict__.get("_hidden_by_self_or_ancestor_explicit_hide", False):
            return
        self._hidden_by_self_or_ancestor_explicit_hide = False
        if self.is_provider_inline_active():
            self.providerInlineLeaveRequested.emit()
            if self.is_provider_inline_active():
                self.end_provider_inline(refresh=False)

    def hideEvent(self, event):  # noqa: N802 - Qt 回调
        self._cancel_search_feedback()
        # WA_WState_Hidden=True 仅在自己或祖先被显式 hide 时置位：
        #   - 关闭设置卡 / 互斥切卡（CardManager 直接 hide 本卡）→ True
        #   - 工作台撑满只 hide 宿主 _settings_fullwindow_host（本卡被动隐藏）
        #     → 外层 hideEvent 的 WA_WState_Hidden 为 False
        anim = self.__dict__.get("_nav_anim")
        if anim is not None and anim.state() == QPropertyAnimation.Running:
            self._set_nav_collapsed(anim.endValue() == 0, animate=False)
        super().hideEvent(event)
        self._hidden_by_self_or_ancestor_explicit_hide = bool(
            self.testAttribute(Qt.WA_WState_Hidden)
        )

    def showEvent(self, event):
        # [T22] 隐藏期主题切换补刷：main_widget 5a 门控把不可见期的主题刷新
        # 置脏跳过（0.7s 级重型卡白刷），显示时在此自愈。scope 含 font 时门控
        # 不生效（标记恒 False），此分支空转无害。
        if getattr(self, "_theme_needs_refresh", False):
            self._theme_needs_refresh = False
            self._refresh_appearance_from_config()
        if not event.spontaneous():
            self._reset_inline_on_reopen()
        if hasattr(self, "llmProviderCard"):
            self.llmProviderCard._refresh_items()
        # 订阅热重载广播（放这里而非 __init__：避免过早拉起 PluginHostService，
        # 后者会连带全量加载智能体 + 启动文件监听，实测约 330ms）
        self._ensure_hot_reload_connected()
        # 重新打开设置卡时恢复正常导航（全宽模式不跨开关保留，分页不动）
        if self.__dict__.get("_fullwindow_mode", False):
            self._apply_fullwidth_mode(self.__dict__.get("_current_tab", "personal"))
        else:
            self._exit_fullwidth_mode()
        # 预热退场：原实现在 2.05s 内把 10 页全量建完（实测 +1105 控件、267ms
        # 构建），且无取消机制——用户关掉设置后 singleShot 照建不误。改为
        # 「停留够久才预热当前页 + 相邻页」，其余页首次进页才付（_ensure_page_ready）。
        self._schedule_idle_prefetch()
        # 打开设置时刷新上下文列表（插件热重载/启停后保持最新）。
        # ★ 仅限「已访问过的页」：未访问页的首次构建由 _ensure_page_ready 付。
        if "context" in self._page_ready:
            self._refresh_context_page()
        super().showEvent(event)


    # 停留多久才预热相邻页：低于此值说明用户只是扫一眼首屏就关，预热是纯浪费
    _IDLE_PREFETCH_MS = 1500
    # 相邻页之间的错峰间隔：单帧只付一页的钱（冷缓存单页可达 60ms）
    _PREFETCH_STEP_MS = 150

    def _schedule_idle_prefetch(self):
        """启动空闲预热定时器（停留 1.5s 且窗口仍可见才触发，见 _prefetch_pages）"""
        try:
            timer = getattr(self, "_idle_prefetch_timer", None)
            if timer is None:
                timer = QTimer(self)
                timer.setSingleShot(True)
                timer.setInterval(self._IDLE_PREFETCH_MS)
                timer.timeout.connect(self._prefetch_pages)
                self._idle_prefetch_timer = timer
            timer.start()
        except RuntimeError:
            pass  # __new__ 桩：无 QObject

    def _prefetch_pages(self):
        """停留够久后预热「当前页 + 前后相邻页」，不碰其余页

        为什么不再全量预热：原实现把 10 页排进 singleShot（`250 + i*200`，2.05s
        内逐页建完，+1105 控件、267ms 构建），用户可能只是看一眼首屏就关，
        白付全部成本且无取消机制。首屏可见时间因此从 ~218ms 涨到 1.26s。

        为什么仍保留少量预热：相邻页是用户最可能点的下一页，停留超 1.5s 说明
        八成在找东西，提前把邻居内容备好，点击时只需付展开动画。
        """
        if not self.isVisible():
            return
        order = self.__dict__.get("_nav_order") or ()
        cur = self.__dict__.get("_current_tab")
        if cur not in order:
            return
        i = order.index(cur)
        targets = [order[j] for j in (i, i + 1, i - 1) if 0 <= j < len(order)]
        self._prefetch_queue = [t for t in dict.fromkeys(targets) if t not in self._page_ready]
        self._prefetch_tick()

    def _prefetch_tick(self):
        """逐页错峰预热：一次只建一页，间隔 _PREFETCH_STEP_MS 再建下一页"""
        queue = self.__dict__.get("_prefetch_queue") or []
        if not queue or not self.isVisible():
            self._prefetch_queue = []
            return
        tab_id = queue.pop(0)
        if tab_id not in self._page_ready:
            try:
                self._ensure_page_ready(tab_id)
            except RuntimeError:
                self._prefetch_queue = []
                return
        if not queue:
            return
        try:
            timer = getattr(self, "_prefetch_step_timer", None)
            if timer is None:
                timer = QTimer(self)
                timer.setSingleShot(True)
                timer.setInterval(self._PREFETCH_STEP_MS)
                timer.timeout.connect(self._prefetch_tick)
                self._prefetch_step_timer = timer
            timer.start()
        except RuntimeError:
            pass  # __new__ 桩：无 QObject

    def set_opacity(self, opacity: float):
        """设置透明度（保留接口，暂不实现动态透明度）"""
        pass
