"""单页消息列表的数据模型（无 Qt 依赖）。

每张消息卡片不再是一个 QWidget / Servo 页面，而是一条 :class:`TranscriptCard`
记录；卡片正文 HTML 由 :mod:`app.widgets.transcript.cards` 生成，整卡 DOM 由
全局唯一的 :class:`app.widgets.transcript.view.TranscriptView` 推送给页面。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional


def new_card_id(role: str = "card") -> str:
    """生成卡片稳定 id（页面 DOM 与 Python 侧的对应键）。"""
    return f"{role}-{uuid.uuid4().hex[:12]}"


@dataclass
class TranscriptCard:
    """一张消息卡片的渲染状态。

    ``html`` 只缓存正文 HTML（由 ``card_render_core`` 管线产出）；整卡 HTML 在
    推送时由 :func:`app.widgets.transcript.cards.render_card_html` 现拼。
    """

    card_id: str
    role: str = "assistant"  # user / assistant / welcome / system
    timestamp: str = ""
    identity: Optional[dict] = None
    model_name: str = ""
    provider_name: str = ""
    config_id: str = ""
    content: Any = ""
    markdown: str = ""
    html: str = ""
    streaming: bool = False
    error: bool = False
    error_message: str = ""
    attachments: List[dict] = field(default_factory=list)
    meta: Dict[str, Any] = field(default_factory=dict)
    seq: int = 0

    def body_html(self) -> str:
        """正文 HTML：优先用缓存的 ``html``，否则由 ``markdown`` 现渲染。"""
        if self.html:
            return self.html
        if self.markdown:
            from app.widgets.transcript.cards import render_markdown_body

            return render_markdown_body(self.markdown, streaming=self.streaming)
        return ""


class TranscriptStore:
    """当前展示会话的卡片序列（按界面顺序）。"""

    def __init__(self) -> None:
        self._cards: List[TranscriptCard] = []
        self._by_id: Dict[str, TranscriptCard] = {}
        self._seq = 0

    def __len__(self) -> int:
        return len(self._cards)

    def __iter__(self) -> Iterator[TranscriptCard]:
        return iter(self._cards)

    def cards(self) -> List[TranscriptCard]:
        return list(self._cards)

    def get(self, card_id: str) -> Optional[TranscriptCard]:
        return self._by_id.get(card_id)

    def index_of(self, card_id: str) -> int:
        card = self._by_id.get(card_id)
        if card is None:
            return -1
        try:
            return self._cards.index(card)
        except ValueError:
            return -1

    def upsert(self, card: TranscriptCard, index: Optional[int] = None) -> TranscriptCard:
        """插入或替换卡片；替换时保持原位置；传 ``index`` 时移动到该位置。

        首次 ``_push`` 已把卡片放进 store，主流程随后 ``_add_chat_widget``
        传入目标插入位，因此已有卡片需按最终序列落位（先摘除再插入）。
        """
        existing = self._by_id.get(card.card_id)
        if existing is not None:
            pos = self._cards.index(existing)
            card.seq = existing.seq
            self._cards[pos] = card
            self._by_id[card.card_id] = card
            if index is not None:
                self._cards.pop(pos)
                target = max(0, min(int(index), len(self._cards)))
                self._cards.insert(target, card)
            return card
        if index is None or index < 0 or index >= len(self._cards):
            self._cards.append(card)
        else:
            self._cards.insert(index, card)
        self._seq += 1
        card.seq = self._seq
        self._by_id[card.card_id] = card
        return card

    def append(self, card: TranscriptCard) -> TranscriptCard:
        return self.upsert(card)

    def remove(self, card_id: str) -> bool:
        card = self._by_id.pop(card_id, None)
        if card is None:
            return False
        try:
            self._cards.remove(card)
        except ValueError:
            return False
        return True

    def clear(self) -> None:
        self._cards.clear()
        self._by_id.clear()
