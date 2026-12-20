"""全局唯一的单页消息列表视图：一个 Servo 页面承载整个消息列表。"""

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
_READY_MARK = "dfx_ready"


def _js(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def _page_document() -> str:
    html = (_WEB_DIR / "index.html").read_text(encoding="utf-8")
    css = (_WEB_DIR / "transcript.css").read_text(encoding="utf-8")
    js = (_WEB_DIR / "transcript.js").read_text(encoding="utf-8")
    return (
        html.replace("<!--BASE_STYLE-->", f'<style id="dfx-base-css">{_base_css()}</style>')
        .replace("<!--STYLE-->", f"<style>{css}</style>")
        .replace("<!--SCRIPT-->", f"<script>{js}</script>")
    )


def _base_css() -> str:
    from app.widgets.transcript.style import build_transcript_css

    return build_transcript_css()


class TranscriptView(ServoView):
    """整个应用唯一的消息列表页面。

    所有会话共用这一个 Servo 页面：切会话时整页替换 DOM（``set_cards``），
    切窗口时 reparent 到激活的聊天窗口。页面自己负责滚动与布局，Python 侧
    只推送卡片 HTML 并接收交互事件。
    """

    cardAction = pyqtSignal(str, str, str)  # card_id, action, payload_json
    pageReady = pyqtSignal()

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
        self.store = TranscriptStore()
        self._adapters: dict = {}
        self._page_ready = False
        self._pending_payloads: list[dict] = []
        self._pending_reset = False
        self._theme_vars: dict[str, str] = {}
        self._font: Optional[dict] = None
        self._hl_css = ""
        self.consoleMessage.connect(self._on_console)
        self.setHtml(_page_document())

    # ── 页面通道 ────────────────────────────────────────────
    def _call(self, method: str, *args) -> None:
        if not self._page_ready:
            return
        payload = ", ".join(_js(arg) for arg in args)
        self.runJavaScript(f"window.DFX&&window.DFX.{method}({payload});")

    def _payload(self, card: TranscriptCard) -> dict:
        return {
            "id": card.card_id,
            "html": render_card_html(card),
            "role": card.role,
            "streaming": bool(card.streaming),
        }

    def _on_console(self, text: str) -> None:
        if not text:
            return
        if text == _READY_MARK:
            self._page_ready = True
            self._on_page_ready()
            return
        if text.startswith(_EVENT_PREFIX):
            raw = text[len(_EVENT_PREFIX):]
            try:
                event = json.loads(raw)
            except Exception:
                logger.debug(f"[transcript] 忽略非法事件: {raw[:200]}")
                return
            if isinstance(event, dict):
                self.cardAction.emit(str(event.get("card") or ""), str(event.get("action") or ""), raw)

    def _on_page_ready(self) -> None:
        if self._theme_vars:
            self._call("setTheme", self._theme_vars)
        if self._hl_css:
            self._call("setHighlightCss", self._hl_css)
        if self._font:
            self._call("setFont", self._font)
        if self._pending_reset:
            self._call("setCards", self._pending_payloads)
            self._pending_reset = False
            self._pending_payloads = []
        elif self._pending_payloads:
            self._call("upsertCards", self._pending_payloads)
            self._pending_payloads = []
        self.pageReady.emit()

    # ── 公开 API ───────────────────────────────────────────
    def register_adapter(self, card_id: str, widget) -> None:
        """记录卡片数据 → TranscriptCardWidget 的反向映射（交互事件回查用）。"""
        self._adapters[card_id] = widget

    def adapter_for(self, card_id: str):
        return self._adapters.get(card_id)

    def set_cards(self, cards: Iterable[TranscriptCard]) -> None:
        """整页替换（切会话 / 历史加载完成）。"""
        self.store.clear()
        payloads: list[dict] = []
        for card in cards:
            self.store.upsert(card)
            payloads.append(self._payload(card))
        if self._page_ready:
            self._call("setCards", payloads)
        else:
            self._pending_reset = True
            self._pending_payloads = payloads

    def upsert_card(self, card: TranscriptCard, *, index: Optional[int] = None) -> None:
        self.store.upsert(card, index=index)
        payload = self._payload(card)
        if self._page_ready:
            self._call("upsertCard", payload)
        else:
            self._pending_payloads.append(payload)

    def upsert_cards(self, cards: Iterable[TranscriptCard]) -> None:
        cards = list(cards)
        for card in cards:
            self.store.upsert(card)
        payloads = [self._payload(card) for card in cards]
        if self._page_ready:
            self._call("upsertCards", payloads)
        else:
            self._pending_payloads.extend(payloads)

    def remove_card(self, card_id: str) -> bool:
        removed = self.store.remove(card_id)
        self._adapters.pop(card_id, None)
        if removed:
            if self._page_ready:
                self._call("removeCard", card_id)
            else:
                self._pending_payloads = [p for p in self._pending_payloads if p.get("id") != card_id]
        return removed

    def clear(self) -> None:
        self.store.clear()
        self._adapters.clear()
        if self._page_ready:
            self._call("clear")
        else:
            self._pending_reset = True
            self._pending_payloads = []

    def set_theme(self, css_vars: dict[str, str], *, highlight_css: str = "") -> None:
        self._theme_vars = {str(k): str(v) for k, v in (css_vars or {}).items()}
        if highlight_css:
            self._hl_css = highlight_css
        self._call("setBaseCss", _base_css())
        self._call("setTheme", self._theme_vars)
        if highlight_css:
            self._call("setHighlightCss", highlight_css)

    def set_font(self, *, family: str = "", mono: str = "", size: int = 0) -> None:
        font = {k: v for k, v in (("family", family), ("mono", mono), ("size", size)) if v}
        if not font:
            return
        self._font = {**(self._font or {}), **font}
        self._call("setFont", font)

    def scroll_to_bottom(self, *, smooth: bool = False) -> None:
        self._call("scrollToBottom", bool(smooth))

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
        layout.addWidget(self, 1)
        self.show()
