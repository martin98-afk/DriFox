"""全局唯一的单页消息列表视图：一个 Servo 页面承载所有会话的消息列表。

每个会话在页面内拥有独立的 ``<section class="tsession">`` DOM 容器与滚动位置；
``switch_session`` 只切显示，不销毁其他会话的 DOM。Python 侧按 session_id 维护
:class:`TranscriptStore` 与 ``TranscriptCardWidget`` 反向映射。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable, Optional

from PyQt5 import sip
from PyQt5.QtCore import pyqtSignal
from loguru import logger

from app.widgets.servo_view import ServoView, chat_servo_owner
from app.widgets.transcript.cards import render_card_html
from app.widgets.transcript.store import TranscriptCard, TranscriptStore

_WEB_DIR = Path(__file__).resolve().parents[2] / "resources" / "web" / "transcript"
_EVENT_PREFIX = "dfx_event:"
_SCROLL_PREFIX = "dfx_scroll:"
_READY_MARK = "dfx_ready"
DEFAULT_SESSION = "default"


def _js(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def _page_document() -> str:
    html = (_WEB_DIR / "index.html").read_text(encoding="utf-8")
    css = (_WEB_DIR / "transcript.css").read_text(encoding="utf-8")
    js = (_WEB_DIR / "transcript.js").read_text(encoding="utf-8")
    chart_urls = _chart_urls()
    try:
        from app.widgets.card_viewers import _code_icon_mask_uri

        chart_icons = {
            "expand": _code_icon_mask_uri("最大化.svg"),
            "save": _code_icon_mask_uri("导入.svg"),
        }
    except Exception:
        chart_icons = {}
    from app.utils.design_tokens import scale_font_size
    from app.widgets.card_render_core import _mmd_theme_vars_js

    chart_config = (
        f"<script>window.DFX_CHART_URLS={_js(chart_urls)};"
        f"window.DFX_CHART_ICONS={_js(chart_icons)};"
        f"window.DFX_MMD_THEME={_mmd_theme_vars_js(scale_font_size(14))};</script>"
    )
    base_css = _base_css() + "\n" + _bubble_vars_css() + "\n" + _output_mode_css()
    return (
        html.replace("<!--BASE_STYLE-->", f'<style id="dfx-base-css">{base_css}</style>')
        .replace("<!--STYLE-->", f"<style>{css}</style>")
        .replace("<!--SCRIPT-->", chart_config + f"<script>{js}</script>")
    )


def _chart_urls() -> dict:
    """单页共享图表库地址，与旧卡片使用相同的本地优先解析规则。"""
    try:
        from app.widgets.card_render_core import _get_echarts_vendor_urls, _get_mermaid_vendor_urls

        mermaid_metrics, mermaid = _get_mermaid_vendor_urls()
        echarts, _wordcloud = _get_echarts_vendor_urls()
        return {"mermaidMetrics": mermaid_metrics, "mermaid": mermaid, "echarts": echarts}
    except Exception:
        return {}


def _base_css() -> str:
    from app.widgets.transcript.style import build_transcript_css

    # 旧多卡片实现为同一会话统一使用一个输出模式。单页复用多个历史回合时，
    # 每条卡片必须按创建时保存的模式独立应用紧凑阅读规则。
    return build_transcript_css().replace(".compact-reading", ".tcard--compact")


def _output_mode_css() -> str:
    """当前消息输出模式（简洁/聚焦总结等）的插件 CSS，单卡 id 替换为单页类名。"""
    try:
        from app.plugins.contracts.message_layout import output_modes, selected_mode
        from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

        modes = [selected_mode(), *output_modes(UIPluginRegistry.get_instance())]
        css = "\n".join(dict.fromkeys(m.css for m in modes if m.css))
        return css.replace("#content-placeholder", ".tcard__body").replace("#tool-content", ".tcard__tools")
    except Exception:
        return ""


def _is_compact_mode() -> bool:
    try:
        from app.plugins.contracts.message_layout import selected_mode

        mode = selected_mode()
        return bool(mode.grouped or mode.layout_for(True).grouped)
    except Exception:
        return False


def _css_color(spec: str) -> str:
    """主题色串（Qt 口径 rgba alpha 0-255）→ CSS 合法颜色（alpha 0-1）。"""
    import re

    s = str(spec or "").strip()
    m = re.match(
        r"rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)(?:\s*,\s*([\d.]+))?\s*\)",
        s,
    )
    if not m:
        return s
    r, g, b = (int(float(x)) for x in m.groups()[:3])
    a = float(m.group(4)) if m.group(4) is not None else 1.0
    if a > 1:
        a = a / 255.0
    return f"rgba({r}, {g}, {b}, {a:.3f})"


def _bubble_vars_css() -> str:
    """气泡配色对齐旧 MessageCard：助手/用户底色经 ensure_bubble_contrast，
    边框取主题 BORDER 的 55% 透明度。"""
    try:
        from PyQt5.QtCore import Qt
        from PyQt5.QtGui import QColor

        from app.utils.design_tokens import Colors
        from app.widgets.modules.identity_header import _qcolor
        from app.widgets.modules.message_bubble import ensure_bubble_contrast

        try:
            Colors.refresh()
        except Exception:
            pass
        assistant_bg = ensure_bubble_contrast(Colors.ASSISTANT_CARD_BG, Colors.CONTENT_BG, "assistant")
        user_bg = ensure_bubble_contrast(Colors.USER_CARD_BG, Colors.CONTENT_BG, "user")
        assistant_bg = _css_color(assistant_bg)
        user_bg = _css_color(user_bg)
        border = _qcolor(Colors.BORDER, QColor(Qt.transparent))
        border.setAlphaF(border.alphaF() * 0.55)
        border_css = f"rgba({border.red()}, {border.green()}, {border.blue()}, {border.alphaF():.3f})"
        return (
            ":root {"
            f"--dfx-assistant-bubble-bg: {assistant_bg};"
            f"--dfx-user-bubble-bg: {user_bg};"
            f"--dfx-bubble-border: {border_css};"
            f"--dfx-card-bg-dim: {_css_color(Colors.CARD_BG_DIM)};"
            "}"
        )
    except Exception:
        return ""


class TranscriptView(ServoView):
    """整个应用唯一的消息列表页面。

    所有会话共用这一个 Servo 页面：每会话一份独立 DOM（``data-session-id``），
    切会话时切换显示容器；切窗口时 reparent 到激活的聊天窗口。页面自己负责
    滚动与布局，Python 侧只推送卡片 HTML 并接收交互事件。
    """

    cardAction = pyqtSignal(str, str, str)  # card_id, action, payload_json
    pageReady = pyqtSignal()
    # 页内滚动指标：session_id, scrollTop, maximum, viewport_height
    scrollMetrics = pyqtSignal(str, int, int, int)
    sessionSwitched = pyqtSignal(str)

    _instance: Optional["TranscriptView"] = None

    @classmethod
    def instance(cls, parent=None, *, chat_owner=None) -> "TranscriptView":
        current = cls._instance
        if current is not None and not sip.isdeleted(current):
            return current
        current = cls(parent, chat_owner=chat_owner)
        cls._instance = current
        return current

    def __init__(self, parent=None, *, chat_owner=None):
        owner = chat_owner if chat_owner is not None else chat_servo_owner(parent)
        super().__init__(parent, transparent=True, chat_owner=owner)
        self.native_cards = True
        self._visible_shells = {}
        self._stores: dict[str, TranscriptStore] = {}
        self._adapters: dict[str, dict] = {}
        self._current_session = DEFAULT_SESSION
        self._page_ready = False
        self._pending_ops: list[tuple[str, tuple]] = []
        self._theme_vars: dict[str, str] = {}
        self._font: Optional[dict] = None
        self._hl_css = ""
        self.consoleMessage.connect(self._on_console)
        try:
            from app.core.infra.ui_event_bus import EV_PLUGIN_ENTRIES_CHANGED, UIEventBus

            UIEventBus.get_instance().subscribe(EV_PLUGIN_ENTRIES_CHANGED, self._on_plugin_entries_changed)
        except Exception:
            pass
        self.setHtml(_page_document())

    def _on_plugin_entries_changed(self, payload=None) -> None:
        self.refresh_all_cards()

    def refresh_all_cards(self) -> None:
        """插件注册表变化（页脚动作/统计等）后重渲染所有已登记卡片。"""
        self._call(
            "setBaseCss",
            _base_css() + "\n" + _bubble_vars_css() + "\n" + _output_mode_css(),
        )
        self._call("setCompact", _is_compact_mode())
        for bucket in list(self._adapters.values()):
            for adapter in list(bucket.values()):
                try:
                    adapter._footer_stats_ts = 0.0
                    adapter._push()
                except Exception:
                    pass

    # ── 会话状态 ──────────────────────────────────────────
    @property
    def current_session_id(self) -> str:
        return self._current_session

    @property
    def store(self) -> TranscriptStore:
        """当前会话的卡片存储（兼容旧单会话调用点）。"""
        return self._store_for(self._current_session)

    def _store_for(self, session_id: Optional[str] = None) -> TranscriptStore:
        sid = str(session_id or self._current_session or DEFAULT_SESSION)
        store = self._stores.get(sid)
        if store is None:
            store = self._stores[sid] = TranscriptStore()
        return store

    def cards(self, session_id: Optional[str] = None) -> list[TranscriptCard]:
        return self._store_for(session_id).cards()

    def switch_session(self, session_id: str) -> None:
        """切到指定会话的 DOM（保留两边 DOM 与滚动位置）。"""
        sid = str(session_id or DEFAULT_SESSION)
        if sid == self._current_session:
            return
        if getattr(self, "_visible_shells", None):
            self._place_shells([])
        self._current_session = sid
        self._store_for(sid)
        self._op("switchSession", sid)
        self.sessionSwitched.emit(sid)

    # ── 页面通道 ────────────────────────────────────────────
    def _call(self, method: str, *args) -> None:
        if not self._page_ready:
            return
        payload = ", ".join(_js(arg) for arg in args)
        self.runJavaScript(f"window.DFX&&window.DFX.{method}({payload});")

    def _op(self, method: str, *args) -> None:
        """卡片/会话操作：页面未就绪时入队，就绪后按顺序回放。"""
        if self._page_ready:
            self._call(method, *args)
        else:
            self._pending_ops.append((method, tuple(args)))

    def _payload(self, card: TranscriptCard, *, index: Optional[int] = None, session_id=None) -> dict:
        native = card.role in ("assistant", "user") and card.card_id in getattr(self, "_adapters", {}).get(
            self._session_of(session_id), {}
        )
        payload = {
            "id": card.card_id,
            "html": render_card_html(card, native=native),
            "role": card.role,
            "streaming": bool(card.streaming),
        }
        if native:
            payload["margins"] = card.meta.get("native_margins", (8, 32) if card.role == "assistant" else (0, 72))
        if index is not None:
            payload["index"] = int(index)
        return payload

    def _session_of(self, session_id: Optional[str]) -> str:
        return str(session_id or self._current_session or DEFAULT_SESSION)

    def _on_console(self, text: str) -> None:
        if not text:
            return
        if text == _READY_MARK:
            self._page_ready = True
            self._on_page_ready()
            return
        if text.startswith(_SCROLL_PREFIX):
            try:
                data = json.loads(text[len(_SCROLL_PREFIX) :])
            except Exception:
                return
            if isinstance(data, dict):
                if "slots" in data and data.get("session") == self._current_session:
                    self._place_shells(data["slots"])
                self.scrollMetrics.emit(
                    str(data.get("session") or ""),
                    int(data.get("top") or 0),
                    int(data.get("maximum") or 0),
                    int(data.get("page") or 0),
                )
            return
        if text.startswith(_EVENT_PREFIX):
            raw = text[len(_EVENT_PREFIX) :]
            try:
                event = json.loads(raw)
            except Exception:
                logger.debug(f"[transcript] 忽略非法事件: {raw[:200]}")
                return
            if isinstance(event, dict):
                if event.get("action") == "outline_mermaid":
                    token = str(event.get("token", ""))
                    svg = event.get("svg")
                    if token.isdigit() and isinstance(svg, str) and len(svg) < 8_000_000:

                        def outlined(result):
                            if result and not sip.isdeleted(self):
                                self._call("showMermaid", token, result)

                        self.outlineSvg(svg, outlined)
                    return
                self.cardAction.emit(str(event.get("card") or ""), str(event.get("action") or ""), raw)

    def paintEvent(self, event):
        from PyQt5.QtGui import QPainter

        painter = QPainter(self)
        for shell in getattr(self, "_visible_shells", {}).values():
            if shell.role == "assistant" and not shell.isHidden():
                body = shell._viewer_container
                painter.fillRect(
                    body.geometry().translated(shell.pos() + shell._assistant_bubble.pos()),
                    shell._assistant_bubble._color,
                )
        painter.end()
        super().paintEvent(event)

    def _place_shells(self, slots):
        visible = {}
        for card_id, x, y, width, body_height in slots:
            adapter = self.adapter_for(card_id, self._current_session)
            if adapter is None:
                continue
            shell = adapter.native_shell()
            shell.place(x, y, width, body_height)
            visible[card_id] = shell
        for key in self._visible_shells.keys() - visible.keys():
            shell = self._visible_shells[key]
            if shell._inline_panels or shell._todo_panel is not None:
                shell._slot = None
                shell.hide()
            else:
                shell.release()
        self._visible_shells = visible
        self.update()

    def _release_shell(self, card_id, adapter):
        self._visible_shells.pop(card_id, None)
        shell = getattr(adapter, "_shell", None)
        if shell is not None:
            shell.release()

    def _on_page_ready(self) -> None:
        if self._theme_vars:
            self._call("setTheme", self._theme_vars)
        if self._hl_css:
            self._call("setHighlightCss", self._hl_css)
        if self._font:
            self._call("setFont", self._font)
        self._call("setCompact", _is_compact_mode())
        pending, self._pending_ops = self._pending_ops, []
        for method, args in pending:
            self._call(method, *args)
        self.pageReady.emit()

    # ── 公开 API ───────────────────────────────────────────
    def register_adapter(self, card_id: str, widget, session_id: Optional[str] = None) -> None:
        """记录卡片数据 → TranscriptCardWidget 的反向映射（交互事件回查用）。"""
        sid = self._session_of(session_id)
        self._adapters.setdefault(sid, {})[card_id] = widget

    def adapter_for(self, card_id: str, session_id: Optional[str] = None):
        if session_id is not None:
            return self._adapters.get(self._session_of(session_id), {}).get(card_id)
        found = self._adapters.get(self._current_session, {}).get(card_id)
        if found is not None:
            return found
        for bucket in self._adapters.values():
            if card_id in bucket:
                return bucket[card_id]
        return None

    def set_cards(self, cards: Iterable[TranscriptCard], session_id: Optional[str] = None) -> None:
        """整页替换某会话（切会话 / 历史加载完成）。"""
        sid = self._session_of(session_id)
        store = self._store_for(sid)
        store.clear()
        payloads: list[dict] = []
        for card in cards:
            store.upsert(card)
            payloads.append(self._payload(card, session_id=sid))
        self._op("setCards", sid, payloads)

    def upsert_card(
        self,
        card: TranscriptCard,
        *,
        index: Optional[int] = None,
        session_id: Optional[str] = None,
    ) -> None:
        sid = self._session_of(session_id)
        store = self._store_for(sid)
        store.upsert(card, index=index)
        pos = store.index_of(card.card_id)
        payload = self._payload(card, session_id=sid, index=pos if pos >= 0 else None)
        self._op("upsertCard", sid, payload)

    def upsert_cards(self, cards: Iterable[TranscriptCard], session_id: Optional[str] = None) -> None:
        sid = self._session_of(session_id)
        store = self._store_for(sid)
        payloads: list[dict] = []
        for card in cards:
            store.upsert(card)
            pos = store.index_of(card.card_id)
            payloads.append(self._payload(card, session_id=sid, index=pos if pos >= 0 else None))
        self._op("upsertCards", sid, payloads)

    def remove_card(self, card_id: str, session_id: Optional[str] = None) -> bool:
        sid = self._session_of(session_id)
        store = self._store_for(sid)
        removed = store.remove(card_id)
        bucket = self._adapters.get(sid)
        if bucket:
            self._release_shell(card_id, bucket.pop(card_id, None))
        if removed:
            self._op("removeCard", sid, card_id)
        return removed

    def fill_tool_body(self, card_id: str, tool_call_id: str, html: str) -> None:
        """把 Python 按需生成的工具详情填入单页中的懒加载占位。"""
        self._call("fillToolBody", str(card_id), str(tool_call_id), str(html or ""))

    def clear(self, session_id: Optional[str] = None) -> None:
        sid = self._session_of(session_id)
        self._store_for(sid).clear()
        for key, adapter in self._adapters.pop(sid, {}).items():
            self._release_shell(key, adapter)
        self._op("clear", sid)

    def set_theme(self, css_vars: dict[str, str], *, highlight_css: str = "") -> None:
        self._theme_vars = {str(k): str(v) for k, v in (css_vars or {}).items()}
        if highlight_css:
            self._hl_css = highlight_css
        self._call("setBaseCss", _base_css() + "\n" + _bubble_vars_css() + "\n" + _output_mode_css())
        self._call("setCompact", _is_compact_mode())
        self._call("setTheme", self._theme_vars)
        if highlight_css:
            self._call("setHighlightCss", highlight_css)

    def set_font(self, *, family: str = "", mono: str = "", size: int = 0) -> None:
        font = {k: v for k, v in (("family", family), ("mono", mono), ("size", size)) if v}
        if not font:
            return
        self._font = {**(self._font or {}), **font}
        self._call("setFont", font)

    def scroll_to_bottom(self, *, smooth: bool = False, session_id: Optional[str] = None) -> None:
        self._op("scrollToBottom", self._session_of(session_id), bool(smooth))

    def attach_to(self, host) -> None:
        """把单页挂进指定聊天窗口（全局唯一 view，多窗口共享 reparent）。"""
        from PyQt5.QtWidgets import QSizePolicy

        container = getattr(host, "chat_container", None)
        layout = getattr(host, "chat_layout", None)
        if container is None or layout is None:
            return
        if self.parentWidget() is container and layout.indexOf(self) >= 0:
            return
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMinimumSize(1, 1)
        layout.insertWidget(0, self, 1)
        self.show()
