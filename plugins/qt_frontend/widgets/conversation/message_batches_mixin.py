"""按轮次分批渲染、占位、后台回收与恢复消息卡片。"""

from __future__ import annotations

import collections
import contextlib
import os
import re
import time
import weakref
from bisect import bisect_left
from typing import Any, Dict, List, Optional

from loguru import logger
from PyQt5 import sip
from PyQt5.QtCore import QEvent, QTimer
from PyQt5.QtWidgets import QApplication, QVBoxLayout, QWidget

from ... import window_registry
from ...dependencies import base_state, base_tokens, chat_session, constants, engine_messages, event_bus
from ...qt.info_bar import InfoBar, InfoBarPosition
from ...session_client import session_ids
from ...utils import memory_governor
from ...utils.scroll_tuning import set_anchored_value
from ..card_render_core import clear_global_render_cache
from ..message_card import MessageCard, create_welcome_card
from ..question_edge_navigator import QuestionBatchIndex
from ..servo_view import ServoView
from ..tab_manager_window import TabManagerWindow
from ..ui_helpers import (
    RestoredHistoryBatches,
    _detach_focus_from_widgets,
    add_message_to_layout,
    cleanup_stale_card_cache,
    delete_widgets_from_layout,
    get_default_timestamp,
    is_widget_alive,
    materialize_batch_with_extras,
    render_batch_to_assistant_card,
    sanitize_user_message_for_display,
    show_diff_viewer,
)
from .reading_position_mixin import _chat_layout_geometry
from .session_support import _start_usage_snapshot, _mw_attr
from .window_host import ConversationHost

ChatSession = chat_session.ChatSession


# 每次完成至少一批离屏卸载，给 Qt 留出绘制与处理下一次输入的时间。
_QUOTA_UNLOAD_BUDGET_S = 0.006
_IDLE_RECYCLE_CARD_LIMIT = 6
_IDLE_RENDER_BUDGET_S = 0.004
_SCROLL_RENDER_BUDGET_S = 0.004

# 自适应高度的历史卡没有固定正文上限，限制冷加载时按字符数推算的占位。
_MAX_ESTIMATED_CARD_H = 16384


def _short_reply_height(batch, area) -> int:
    """只为数段明确无需折行的纯文字预留高度。其余内容沿用保守估算。"""
    if len(batch) != 1 or not isinstance(batch[0], dict) or batch[0].get("role") != "assistant":
        return 0
    message = batch[0]
    text = message.get("content")
    if not isinstance(text, str) or len(text) > 256 or "\n\n" not in text:
        return 0
    if any(message.get(key) for key in ("_image_attachments", "tool_calls", "reasoning_content", "_output_phase")):
        return 0
    paragraphs = text.split("\n\n")
    if not 2 <= len(paragraphs) <= 4 or any(not re.fullmatch(r"[\w ，。！？、：；,.!?]+", p) for p in paragraphs):
        return 0
    from ...utils.design_tokens import get_ui_font_size, scale_font_size

    px = max(8, int(scale_font_size(get_ui_font_size())))
    viewport = area.viewport()
    if viewport is None or max(map(len, paragraphs)) * px * 2 > viewport.width() - 40:
        return 0
    # 普通卡页脚与正文上下留白实测约 62 px。与网页 p 的 1.75 倍行高、
    # 8 px 段间距一致，Markdown 空行不额外占一行。首报仍以实际高度为准。
    lines = len(paragraphs)
    return 62 + round(lines * px * 1.75) + (lines - 1) * 8


def _chat_message_cards(layout):
    """拖动和松手共用布局成员快照。跳过历史占位、间隔和非消息控件。"""
    if callable(getattr(type(layout), "message_widgets", None)):
        for widget in layout.message_widgets():
            if isinstance(widget, MessageCard):
                yield widget
        return
    for i in range(layout.count()):
        item = layout.itemAt(i)
        if item and isinstance(widget := item.widget(), MessageCard):
            yield widget


def _schedule_lazy_batch(host, delay: int) -> None:
    """首批和后续补建共用窗口的单次定时器，切走时可以撤销。"""
    timer = host.__dict__.get("_lazy_batch_timer")
    if timer is None:
        # 未构造 Qt 窗口的独立队列调用方沿用单次投递。
        QTimer.singleShot(delay, host._process_next_lazy_batch)
    else:
        timer.start(delay)


class _LazyCardQueue:
    """按对象身份去重，队首出队和重复入队均无需扫描历史卡片。"""

    __slots__ = ("_cards",)

    def __init__(self, cards=()):
        self._cards = collections.OrderedDict((id(card), card) for card in cards)

    def __len__(self):
        return len(self._cards)

    def __iter__(self):
        return iter(self._cards.values())

    def __contains__(self, card):
        return id(card) in self._cards

    def append(self, card):
        self._cards[id(card)] = card

    def extend(self, cards):
        for card in cards:
            self.append(card)

    def popleft(self):
        return self._cards.popitem(last=False)[1]

    def clear(self):
        self._cards.clear()


def _clear_lazy_queue(host) -> None:
    """清空、驻留、切会话和关窗都同步取消旧队列的唤醒与预取。"""
    timer = host.__dict__.get("_lazy_batch_timer")
    if timer is not None:
        timer.stop()
    host._pending_lazy_cards.clear()
    host._lazy_batch_timer_active = False
    host._loading_session = False
    host.__dict__.pop("_after_history_drain", None)


@contextlib.contextmanager
def _defer_placeholder_layout(host):
    """卡片与等高占位互换时只排版一次，避免阅读锚点追逐缺卡或两者共存的中间位置。"""
    layout = _mw_attr(host, "chat_layout")
    if not isinstance(layout, QVBoxLayout) or not layout.isEnabled():
        yield
        return
    layout.setEnabled(False)
    try:
        yield
    finally:
        layout.setEnabled(True)
        layout.activate()
        if host.__dict__.pop("_pending_history_layout", False):
            # 锚点必须先看到最终卡片位置。提前更新范围会按旧坐标误加底部留白。
            QApplication.sendEvent(host.chat_scroll_area, QEvent(QEvent.LayoutRequest))


def _measure_recycled_batch(host, cards):
    """拆走视图前记录占位高度、首槽及正文外开销，供强制和空闲回收共用。"""
    alive = []
    total = 0
    first = -1
    overhead = None
    for card in cards:
        if not isinstance(card, MessageCard) or not host._is_widget_alive(card):
            continue
        try:
            if first < 0:
                first = host.chat_layout.indexOf(card)
            height = card.height()
        except RuntimeError:
            continue
        if overhead is None and (viewer := getattr(card, "viewer", None)) is not None:
            try:
                overhead = int(height) - int(viewer.height())
            except RuntimeError, ValueError, TypeError:
                pass
        total += height
        alive.append(card)
    # 多槽变一槽，需要在占位内保留原来的 n-1 条间距。
    return alive, total + host._batch_slot_gap(len(alive)), first, overhead


def _still_owns_batch(host, batches, index, cards):
    """插件摘下视图时可能重建本批卡片、截断或切换会话。"""
    return batches is host._batch_cards and index < len(batches) and batches[index] is cards


def _rendered_web_pages(card) -> int:
    """渲染配额只计正文持有的 Servo 视图。插件正文可以嵌入多个网页。"""
    if not getattr(card, "_lazy_rendered", False):
        return 0
    viewer = getattr(card, "viewer", None)
    if isinstance(viewer, ServoView):
        return 1
    if isinstance(viewer, QWidget) and getattr(getattr(card, "_output_mode", None), "view_factory", None):
        return len(viewer.findChildren(ServoView))
    return 0


class MessageBatchMixin(ConversationHost):
    @staticmethod
    def _qt_widget_alive(widget) -> bool:
        """判断 widget 的 C++ 对象是否**真的**还活着（含父链）

        🛡️ 单点 ``sip.isdeleted(widget)`` 不可靠：widget ``setParent(容器)`` 后
        ownership 归 C++，父容器析构时 Qt 会递归删除子对象，而 sip 未必及时
        标记到每一个子对象。此时对它调任何方法（哪怕只是 ``hide()``）都是
        access violation —— **无法被 try/except 捕获**，直接闪退。

        父链探测能覆盖这一类：若 widget 自身存活，其父链必然存活；父链任一
        环被删，则它早已随父被递归删除。

        注意：本方法只能降低风险，不能替代生命周期管理。缓存持有 widget 时
        应同时挂 ``destroyed`` 信号（见 ``_get_or_create_welcome_card``）。
        """
        if widget is None:
            return False
        try:
            from PyQt5 import sip

            cur = widget
            for _ in range(32):  # 深度上界，防御父链成环
                if cur is None:
                    return True
                if sip.isdeleted(cur):
                    return False
                cur = cur.parent()
            return True
        except Exception:
            return False

    def _load_message_batch(self, initial: bool = False, *, first_run: int = 0):
        """按当前可见窗口加载消息。"""
        session = self.session_manager.get_current_session()
        if session:
            self._displayed_session_id = session.session_id
            # 关键修复：同步 _current_session_id 与实际显示的会话
            self._current_session_id = session.session_id

        visible_batches = self._message_batch[self._visible_batch_start : self._visible_batch_end]
        self._suspend_auto_scroll = not initial
        self._loading_session = True  # 标记加载状态，懒渲染期间保持滚动
        # 🐛 切会话时必须清掉上一个会话遗留的「用户在读历史」状态：否则加载期间
        # 内容一边撑高、滚动条 maximum 一边增大，_on_scroll_changed 会把 away 置
        # True，于是加载完成的强制滚底被守卫拦下 → 新会话停在历史中间而不是底部。
        self._reset_bottom_follow()
        self._initial_scroll_to_bottom = False  # 重置滚底标记，让首次懒渲染强制滚底
        # [T-011 §3] 首屏只建视口内的 tail 批，其余批次用等高占位撑住总高，
        # 占位进入视口或邻域时复用正常的恢复路径。DRIFOX_FIRST_PAINT_BATCHES=0 时整批建卡。
        tail_n = (first_run or self._first_paint_batch_count()) if initial else 0
        head_count = max(0, len(visible_batches) - tail_n) if tail_n else 0
        try:
            if head_count > 0:
                head = visible_batches[:head_count]
                # 多个占位逐个 show 会让滚动区反复改高。尾部真实卡片仍在布局恢复后创建。
                with _defer_placeholder_layout(self):
                    for i, batch in enumerate(head):
                        idx = self._visible_batch_start + i
                        placed = self._install_batch_placeholder(
                            idx, self._estimate_batch_height(batch), self.chat_layout.count()
                        )
                        if not placed:
                            self._render_message_to_card([batch], batch_offset=idx)
                self._render_message_to_card(
                    visible_batches[head_count:],
                    batch_offset=self._visible_batch_start + head_count,
                )
            else:
                self._render_message_to_card(
                    visible_batches,
                    batch_offset=self._visible_batch_start,
                )
        finally:
            self._suspend_auto_scroll = False

        # 尾屏直接建卡，未经过上方批次的占位流程。让短段落在网页首报前也
        # 预留相同的高度，避免超时揭示后整屏再往上跳。已测量过的卡片不重钉。
        if initial and tail_n:
            reserve = 0
            if first_run:
                from ..history_scene import mixed_rows

                run = visible_batches[head_count:]
                if mixed_rows(run):
                    # 仅给混排首组申请同一行数的画布，消息布局继续使用各自的真实高度。
                    reserve = min(448, max(self._estimate_batch_height(batch) for batch in run))
            for offset in range(head_count, len(visible_batches)):
                cards = self._batch_cards[self._visible_batch_start + offset]
                if not cards or len(cards) != 1 or type(cards[0]) is not MessageCard:
                    continue
                card = cards[0]
                if reserve and card.role == "assistant" and card.viewer is None and not card._streaming:
                    gate = self._history_first_paint_gate()
                    card._initial_rows = reserve, (weakref.ref(gate), gate.session_id)
                    # 同尺寸骨架与正文可以共用映射代次。首组也要由真实内容帧签收。
                    if card.__dict__.get("_history_cover") is None:
                        card.show_history_cover()
                    card._history_cover._reserve_rows = reserve
                    card._history_cover._opening_natural = True
                    card._opening_cover = weakref.ref(card._history_cover)
                if card.viewer is None and not card._layout_height_pinned and not card._streaming:
                    if height := _short_reply_height(visible_batches[offset], self.chat_scroll_area):
                        card.pin_layout_height(height)

        # 长历史在首次显示前确定滑块长度，按下和移动时使用同一条轨道。
        if initial and self._visible_batch_start:
            self._prepare_history_drag_range()

        # 只有原生提问或首屏全是占位时没有渲染回调，加载状态在同步建卡后收口。
        if not self._pending_lazy_cards and not self._lazy_batch_timer_active:
            self._loading_session = False

        # 节点预览在懒渲染完成后处理（时间线 widget 已不显示，仅维持数据）
        self._update_node_preview()
        self._refresh_context_usage_indicator()

    def _first_paint_batch_count(self) -> int:
        """[T-011 §3] 首屏保留的 tail 批次数；2 = 默认（explore T-019 实测 -55.7%），0 = 关闭（旧行为）。"""
        try:
            v = int(os.environ.get("DRIFOX_FIRST_PAINT_BATCHES", "2"))
            return v if v > 0 else 0
        except TypeError, ValueError:
            return 2

    def _estimate_batch_height(self, batch) -> int:
        """估算历史批次对应的一张卡片，给估高留出 15% 余量。

        历史卡片（``_is_history``）把工具与思考整体折叠进 ``#tool-section``
        （``data-collapsed=true`` 时 ``#tool-content`` 高 0；展开也限高 600）。
        工具结果正文不可见，不得按可见正文行数计价 —— 否则多轮工具批次（子代理
        会话常见：数十次工具调用、十余万字符结果）占位直接顶到 16k 上限，首屏
        总高虚增十倍、滚轮行程极长，要等对应批次重建落定才收回正常。
        折叠态只保留一行标题条，按两行高计入。
        """
        try:
            from ...utils.design_tokens import get_ui_font_size, scale_font_size
            from ..card_viewers import PlainTextViewer

            viewport = self.chat_scroll_area.viewport()
            viewport_w = max(320, viewport.width() - 40) if viewport is not None else 320
            px = max(8, int(scale_font_size(get_ui_font_size())))
            cols = max(8, viewport_w // px)
            first = batch[0] if batch and isinstance(batch[0], dict) else {}
            overhead = 150
            # 首次占位估算与单帧的物理像素预算无关。重建已有卡片时使用实测高度。
            if short_height := _short_reply_height(batch, self.chat_scroll_area):
                return short_height
            body_cap = _MAX_ESTIMATED_CARD_H
            if first.get("role") == "user":
                body_cap = PlainTextViewer.MAX_HEIGHT
                if first.get("_image_attachments"):
                    overhead += MessageCard.IMAGE_STRIP_MIN_HEIGHT

            # 只计可见正文（助手/用户 content）；tool 消息与思考在历史卡折叠区。
            line_height = int(px * 1.65)
            # 单行短消息实际约 84–90 px。套用复杂卡片的 150 px 固定开销会在
            # 会话切回时临时撑出滚动条，随后挤窄视口并再次触发全部卡片的换行。
            # 仅收紧确定能放入半行的普通文本，带工具、图片或块级标记时仍保守估算。
            short_text = first.get("content")
            if (
                first.get("role") in ("user", "assistant")
                and len(batch) == 1
                and isinstance(short_text, str)
                and 0 < len(short_text) <= cols // 2
                and not any(first.get(key) for key in ("_image_attachments", "tool_calls", "reasoning_content"))
                and re.fullmatch(r"[\w ，。！？、：；,.!?]+", short_text)
            ):
                overhead = max(64, 4 * px)
            body = 0
            has_folded = False
            for msg in batch or []:
                if not isinstance(msg, dict):
                    continue
                if msg.get("role") == "tool":
                    has_folded = True
                    continue
                if msg.get("reasoning_content"):
                    has_folded = True
                content = msg.get("content", "")
                text = content if isinstance(content, str) else engine_messages.content_to_text(content)
                if not text.strip() and msg.get("tool_calls"):
                    # 纯工具轮次的助手消息没有可见正文（content 空），只贡献折叠区
                    has_folded = True
                    continue
                # 每个显示行至多容纳 cols 个字符和一个换行。超过上限时无需拆分全文。
                remaining = (body_cap - body + line_height - 1) // line_height
                if len(text) >= remaining * (cols + 1):
                    return overhead + body_cap
                if len(text) <= cols:
                    lines = 1 + text.count("\n")
                else:
                    segments = text.split("\n")
                    # 空行也占一行，仅对超宽行补算折行数。
                    lines = len(segments) + sum((len(seg) - 1) // cols for seg in segments if len(seg) > cols)
                body += lines * line_height
                if body >= body_cap:
                    break
            if has_folded:
                body += line_height * 2  # 折叠态标题条（#tool-separator + 内边距）
            return min(int((overhead + body) * 1.15), overhead + body_cap)
        except Exception:  # noqa: BLE001 - 估算失败退回保守值
            return 600

    def _history_window_for_display(self, session) -> List[Dict[str, Any]]:
        """为首屏读取有限历史窗口，失败或未持久化会话时回退全量消息。"""
        messages = list(session.messages)
        self._history_window_active = False
        reader = getattr(self.history_manager, "get_session_message_window", None)
        if not callable(reader) or len(messages) <= self._history_window_limit:
            self._history_loaded_start = 0
            return messages
        try:
            result = reader(session.session_id, limit=self._history_window_limit)
        except Exception as exc:  # noqa: BLE001 - 历史窗口失败不影响会话打开
            logger.debug(f"[HistoryWindow] 首屏窗口读取失败，回退全量: {exc}")
            self._history_loaded_start = 0
            return messages
        window = result.get("messages") if isinstance(result, dict) else None
        start = int(result.get("start_index", 0) or 0) if isinstance(result, dict) else 0
        count = (
            int(result.get("message_count", len(messages)) or len(messages))
            if isinstance(result, dict)
            else len(messages)
        )
        if not isinstance(window, list) or not window or start <= 0 or count <= len(window):
            self._history_loaded_start = 0
            return messages
        self._history_window_active = True
        self._history_loaded_start = start
        self._history_has_more_before = bool(result.get("has_more_before", start > 0))
        return window

    def _load_more_history_window(self) -> bool:
        """读取一页更早消息并插入当前投影，返回是否成功插入。"""
        if not self._history_window_active or not self._history_has_more_before:
            return False
        session = self.session_manager.get_current_session()
        reader = getattr(self.history_manager, "get_session_message_window", None)
        if session is None or not callable(reader):
            return False
        try:
            result = reader(
                session.session_id, before_index=self._history_loaded_start, limit=self._history_window_limit
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[HistoryWindow] 追加窗口读取失败: {exc}")
            return False
        older = result.get("messages") if isinstance(result, dict) else None
        if not isinstance(older, list) or not older:
            self._history_has_more_before = False
            return False

        old_start = self._visible_batch_start
        old_batches = list(self._message_batch)
        # 当前窗口可能在读取后追加了新消息，按绝对索引从会话取最新尾部。
        current = list(session.messages[self._history_loaded_start :])
        compaction_cache = getattr(session, "compaction_cache", None)
        combined = engine_messages.group_messages_for_display(list(older) + current, compaction_cache=compaction_cache)
        # 只有新增的前缀需要重建卡片。旧批次已经在布局中，整体向后平移。
        prepend_count = max(0, len(combined) - len(old_batches))
        if prepend_count <= 0:
            self._history_loaded_start = int(result.get("start_index", 0) or 0)
            self._history_has_more_before = bool(result.get("has_more_before", False))
            return False
        self._message_batch = combined
        old_cards = list(self._batch_cards)
        self._batch_cards = [None] * prepend_count + old_cards
        self._build_user_prefix_cache()
        self._batch_placeholders = {index + prepend_count: widget for index, widget in self._batch_placeholders.items()}
        self._batch_placeholder_overhead = {
            index + prepend_count: value for index, value in self._batch_placeholder_overhead.items()
        }
        self._visible_batch_start = old_start + prepend_count
        self._visible_batch_end += prepend_count
        self._history_loaded_start = int(result.get("start_index", 0) or 0)
        self._history_has_more_before = bool(result.get("has_more_before", self._history_loaded_start > 0))
        self._prepend_history_batches(
            old_start, old_start + prepend_count, max(1, self.chat_scroll_area.viewport().height())
        )
        return True

    def _has_more_history_batches(self) -> bool:
        return self._visible_batch_start > 0 or self._history_has_more_before

    def _load_more_history_batches(self):
        if self._is_loading_history_batches or not self._has_more_history_batches():
            return
        if self._visible_batch_start <= 0 and self._history_has_more_before:
            self._is_loading_history_batches = True
            try:
                self._load_more_history_window()
            finally:
                self._is_loading_history_batches = False
            QTimer.singleShot(0, self._recycle_lru_batches)
            return
        scroll_bar = self.chat_scroll_area.verticalScrollBar()
        top = scroll_bar.value()
        anchor = None
        offset = 0
        for index in range(self.chat_layout.count()):
            widget = self.chat_layout.itemAt(index).widget()
            if widget is not None and widget.isVisible() and widget.geometry().bottom() >= top:
                anchor, offset = widget, widget.y() - top
                break

        old_start = self._visible_batch_start
        new_start = max(0, old_start - self._incremental_visible_batch_count)
        self._is_loading_history_batches = True
        try:
            self._prepend_history_batches(new_start, old_start, max(1, self.chat_scroll_area.viewport().height()))
            if anchor is not None and self._is_widget_alive(anchor) and anchor.parentWidget() is self.chat_container:
                # 同一轮布局中只补回阅读卡实际移动的距离，屏下卡片同时落高不会计入。
                with self._programmatic_scroll():
                    self.chat_layout.activate()
                    QApplication.sendEvent(self.chat_scroll_area, QEvent(QEvent.LayoutRequest))
                    set_anchored_value(self.chat_scroll_area, anchor.y() - offset)
        finally:
            self._is_loading_history_batches = False
        QTimer.singleShot(0, self._recycle_lru_batches)

    def _prepend_history_batches(self, start: int, end: int, eager_height: int) -> None:
        """在顶部按原序补槽。普通翻页先建邻近一屏，定点跳转只为途经批次保留位置。"""
        for idx in range(end - 1, start - 1, -1):
            batch = self._message_batch[idx]
            if batch:
                height = self._estimate_batch_height(batch)
                defer = eager_height <= 0 and self._batch_cards[idx] is None
                if not defer or not self._install_batch_placeholder(idx, height, 0):
                    self._render_message_to_card([batch], insert_at_top=True, batch_offset=idx)
                    if self.chat_container.isVisible():
                        for card in self._batch_cards[idx] or ():
                            card.show()
                eager_height -= height
            self._visible_batch_start = idx

    # ── 批次卸载占位：消除回收导致的高度塌陷 ────────────────────

    def _batch_slot_gap(self, card_count: int) -> int:
        """批次内卡片占据的布局槽间距总和（``(n-1) × spacing``）。

        一个含 n 张卡的批次在 ``chat_layout`` 里占 n 个槽、n-1 条间距；
        卸载后只留 **1 个**占位槽。因此「等高占位」必须把这 n-1 条间距
        一并补上，否则容器总高在回收瞬间变矮 ``(n-1) × spacing`` ——
        视口内容整体上移，滚动连续跳变（多卡批次 = 真实会话常态）。
        """
        if card_count <= 1:
            return 0
        try:
            spacing = int(self.chat_layout.spacing())
        except AttributeError, RuntimeError, TypeError, ValueError:
            return 0
        return max(0, spacing) * (card_count - 1)

    def _batch_layout_height(self, cards: list) -> int:
        """批次在布局中实际占据的高度（卡高之和 + 槽内间距）。

        卸载（建等高占位）与还原（把高度还给新卡）两侧必须用同一口径，
        否则差额会累积进布局。
        """
        alive = [c for c in cards or [] if self._is_widget_alive(c)]
        if not alive:
            return 0
        total = 0
        for card in alive:
            try:
                total += int(card.height())
            except RuntimeError, TypeError, ValueError:
                continue
        return total + self._batch_slot_gap(len(alive))

    def _install_batch_placeholder(
        self, batch_idx: int, height: int, layout_index: int, content_overhead: int | None = None
    ) -> bool:
        """卸载批次后在原位留一个等高空白占位。

        目的：B4 回收把卡片从 chat_layout 移除后，容器高度会瞬间归零，随后卡片
        高度再异步上报（WebEngine 80ms 防抖）。这段窗口里滚动条的 maximum
        先塌后涨，正好与 `_ensure_at_bottom` 的 8×300ms 重试链重叠 —— 长对话
        滚动时会持续抖动。留一个等高占位可让总高度在回收瞬间保持不变。

        Args:
            batch_idx: 被卸载的批次索引
            height: 被移除卡片在布局中占据的高度（卡高 + 槽内间距，见
                ``_batch_layout_height``；<=0 时不安装）
            layout_index: 被移除的第一张卡片在 chat_layout 中的位置
            content_overhead: 卸载时量出的卡片固定开销 K（viewer 之外的部分）。
                重建时用它把增量还原成「卡片真实变化」，避免锚定补偿失真。

        Returns:
            是否成功安装。False = 调用方必须回退到「滚动值补偿」的旧行为。
        """
        if height <= 0 or layout_index < 0:
            return False
        try:
            from ..history_span import HistorySpan

            spacer = HistorySpan(self.chat_container)
            spacer._placeholder_batch_hint = batch_idx
            spacer.setFixedHeight(height)
            self.chat_layout.insertWidget(min(layout_index, self.chat_layout.count()), spacer)
            old = self._batch_placeholders.get(batch_idx)
            if old is not None:
                self._remove_placeholder_widget(old)
            self._batch_placeholders[batch_idx] = spacer
            if self.chat_container.isVisible():
                spacer.show()
            if content_overhead is not None:
                # 桩/旧实例可能没有该字段（测试用 __new__ 构造），按需补建。
                # ⚠️ 不能写 getattr(self, "_x", None)：未经 __init__ 的 PyQt 桩上
                # 带默认值的 getattr 仍抛 RuntimeError（super-class __init__ never called）。
                try:
                    overheads = self._batch_placeholder_overhead
                except AttributeError, RuntimeError:
                    overheads = {}
                    self._batch_placeholder_overhead = overheads
                overheads[batch_idx] = int(content_overhead)
            return True
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[virtual-scroll] 批次 {batch_idx} 占位安装失败，回退补偿: {e}")
            return False

    def _remove_placeholder_widget(self, widget) -> None:
        """从布局摘掉并销毁一个占位控件（全程吞异常，不能影响回收主流程）"""
        try:
            if widget is None or sip.isdeleted(widget):
                return
            from ..history_span import HistorySpan

            self.chat_layout.removeWidget(widget)
            widget.hide()
            # 空白占位没有渲染资源，保留父对象直到删除，避免创建临时顶层窗口。
            if type(widget) is not HistorySpan:
                widget.setParent(None)
            widget.deleteLater()
        except Exception:
            pass

    def _take_batch_placeholder(self, batch_idx: int):
        """取出并移除 batch_idx 的占位，返回 ``(布局位置, 占位高度)``。

        供 `_render_message_to_card` 在重建该批次时把新卡片插回原位 —— 这是
        「用占位换来的高度稳定」必须付的代价：顺序要显式还回去，否则新卡片
        会被追加到末尾，消息顺序错乱。

        高度同样必须还回去：新建卡片从最小高度（40px）起步，而占位是回收瞬间
        的实高 H。若把 H 丢掉，重建会让容器总高骤降 Σ(H-40)，随后的锚点补偿
        据此算出巨大的 `_delta` 把视口拽走 —— 用户看到「一滚到底就自动弹回
        上方」，并由此再触发一轮回收，形成永远到不了底的自激回路（T42）。

        Returns:
            ``(index, height)``；占位不存在 / 已销毁 / 不在布局中时返回 None。
        """
        widget = self._batch_placeholders.pop(batch_idx, None)
        if widget is None:
            return None
        try:
            if sip.isdeleted(widget):
                return None
            index = self.chat_layout.indexOf(widget)
            height = widget.height()
            self._remove_placeholder_widget(widget)
            if index < 0:
                return None
            return (index, height)
        except Exception:
            return None

    def _pop_batch_overhead(self, batch_idx: int) -> int | None:
        """取出并注销该占位批次记录的卡片固定开销 K（一次性）。

        与 `_take_batch_placeholder` 分开是为了不破坏后者的返回签名；调用方总是
        成对调用这两个。
        """
        # 同上：桩实例上带默认值的 getattr 会抛 RuntimeError
        try:
            overheads = self._batch_placeholder_overhead
        except AttributeError, RuntimeError:
            return None
        return overheads.pop(batch_idx, None)

    def _apply_placeholder_height(self, cards: list, height: int, content_overhead: int | None = None) -> None:
        """把占位高度还原到重建出来的卡片上（T42 高度守恒）。

        新建卡片从 MessageCard 最小高度（40px）起步，直接进布局会让容器总高在
        重建瞬间骤降；上方批次的锚点补偿据此算出巨大负 `_delta` 把视口拽走，
        表现为「一滚到底就自动弹回上方」，并再触发一轮回收形成自激。

        传入的 ``height`` 是**布局高度**（含槽内间距），而卡片插回布局后间距
        由 Qt 自动补回，故先扣掉 gap 再分配，否则总高凭空多出
        ``(n-1) × spacing``。

        ``content_overhead``（K）随高度一起还给卡片：解锁 `_apply_viewer_height`
        按「卡片真实变化」记账（见 `MessageCard.pin_layout_height`）。没有它，
        新卡只能按 viewer 从 40 起步的口径上报增量，外层锚定补偿会据此把视口
        拽走数百 px —— 滚动时动态加载卡片后「滚轮到处乱飞」的直接成因。

        单卡批次（绝大多数，历史消息按 user 轮分组）：占位就是这张卡的实高，
        直接钉回。
        多卡批次：无法逐张还原分配，均摊保证**总高**守恒，余数补给末卡；
        单卡误差由随后的异步高度上报收敛。

        只钉「起步高度」，不阻止后续上报改写（与 `_commit_viewer_height`
        的 setFixedHeight 同语义，不会锁死）。
        """
        if height <= 0 or not cards:
            return
        alive = [c for c in cards if self._is_widget_alive(c)]
        if not alive:
            return
        budget = height - self._batch_slot_gap(len(alive))
        if budget <= 0:
            return
        if len(alive) == 1:
            targets = [budget]
        else:
            share, remainder = divmod(budget, len(alive))
            targets = [share] * (len(alive) - 1) + [share + remainder]
        for card, target in zip(alive, targets):
            try:
                # pin_layout_height = setFixedHeight + 钉死标记：viewer 首个真实
                # 高度上报时由卡片侧解除（_unpin_layout_height）。若只裸钉不解除，
                # H 与内容实际高度的差会被布局压给气泡 + 页脚（页脚拉伸畸变）。
                card.pin_layout_height(max(1, target), content_overhead=content_overhead)
                if getattr(card, "_layout_height_pinned", False):
                    # 🐛 首报补偿方向不能靠 mapTo：重建刚 insertWidget + setFixedHeight，
                    # Qt 布局要下一拍才传播，此刻 mapTo 读到 y=0 → 视口内/下方的卡会被
                    # 误判成「整卡在视口上方」，外层对 delta 施加 value += delta 把视口
                    # 拽走（实测 120~300px，滚动时反复出现 = 滚轮乱跳）。
                    # 改为记录「插入位置之前的累计布局高度」：之前各项的 height() 都是
                    # 已落定的稳定值，不依赖待传播的布局。一次性令牌，首报消费后清除。
                    card._rebuild_above_px = self._layout_offset_before(card)
            except RuntimeError, AttributeError:
                continue

    def _layout_offset_before(self, card) -> int:
        """``card`` 在 ``chat_layout`` 中之前的累计布局高度（含槽间距）。

        供重建卡首报时判定「是否整卡在视口上方」。与 ``card.mapTo()`` 的区别是
        只读**其它**控件的 height()——它们已经落定；重建卡自身的几何（尚未传播）
        完全不参与，因此不受 ``y=0`` 中间态影响。
        """
        total = 0
        try:
            count = int(self.chat_layout.count())
            spacing = max(0, int(self.chat_layout.spacing()))
        except AttributeError, RuntimeError, TypeError, ValueError:
            return 0
        for i in range(count):
            item = self.chat_layout.itemAt(i)
            widget = item.widget() if item is not None else None
            if widget is card:
                return total
            if widget is None or not self._is_widget_alive(widget):
                continue
            try:
                total += int(widget.height()) + spacing
            except RuntimeError, TypeError, ValueError:
                continue
        return total

    def _clear_batch_placeholders(self, remove_from_layout: bool = True):
        """清空全部批次占位。会话切换 / 布局重建时必须调用，防止索引错位。

        Args:
            remove_from_layout: 是否同时从 chat_layout 摘除并销毁。
                布局本身马上要被整体清空时传 False，省一轮开销。
        """
        self._history_drag_full = False
        widgets = list(self._batch_placeholders.values())
        self._batch_placeholders.clear()
        try:
            self._batch_placeholder_overhead.clear()
        except AttributeError, RuntimeError:
            pass
        if not remove_from_layout:
            return
        for w in widgets:
            self._remove_placeholder_widget(w)

    def _restore_placeholders_in_viewport(self, *, ahead: int = 0) -> int:
        """同步重建与视口直接相交的占位批次（不等 500ms 防抖到期）。

        滚动停顿后视口若落在占位区，等 `_virtual_scroll_timer` 自然到期再走
        `_recycle_out_of_view_batches` 第 1.5 步，用户要多等 500ms 纯空白。
        本方法在滚动同步时原位重建视口内的占位。持续输入时分拍建卡，
        下一拍重新检查视口，WebEngine 渲染仍由懒渲染队列调度。

        幂等：重建摘掉占位（`_take_batch_placeholder`），下次调用不再命中。
        默认只处理与视口直接相交的批次。前方预取每拍至多建一个批次，
        超过两屏的邻域仍交给防抖路径。

        Returns:
            本次重建的批次数。
        """
        if self._is_virtual_recycling or not self._batch_placeholders:
            return 0
        rng = self._viewport_batch_range()
        if rng is None:
            return 0
        vp_start, vp_end = rng
        scrolling = self._has_recent_user_scroll_input()
        replay = getattr(self.__dict__.get("chat_container"), "_scene_replay", False)
        budget = _SCROLL_RENDER_BUDGET_S if scrolling and (ahead or not replay) else 0.007
        deadline = time.perf_counter() + budget
        # 先恢复视口上沿的阅读位置。合并占位切开时倒序插入，字典顺序会先锁住下方卡片。
        if ahead:
            bar = self.chat_scroll_area.verticalScrollBar()
            height = self.chat_scroll_area.viewport().height()
            distance = self._history_lookahead(height, ahead)
            # 普通滚速下，历史快照已覆盖视口，只需提前一屏准备冷页。
            # 过早拆掉第二屏的占位会挤走返程要用的页面。快速滚动仍按实测距离预取。
            scene = self.chat_container.__dict__.get("_session_scene")
            if distance <= 2 * height and scene is not None and scene.active and scene.prepared:
                distance = height
            # 首次微调只预取半屏，避免离得很远的原生气泡换掉估高，打断当前滚动。
            # 视口内占位始终立即恢复，连续输入或整格滚轮保持原有预取距离。
            if self.__dict__.get("_fine_wheel_until", 0) > time.monotonic():
                distance = min(distance, height // 2)
            low = bar.value() + (height if ahead > 0 else -distance)
            edge = vp_end if ahead > 0 else vp_start
            horizon = 8
            if distance > 2 * height and self.chat_container.__dict__.get("_retained_handoff"):
                # 已显示页面和飞行中的页面共用八个槽位，每个剩余槽至多再跨一个问题和一张回复。
                visible = sum(
                    bool(batch and batch[0].get("role") == "assistant")
                    for batch in self._message_batch[vp_start : vp_end + 1]
                )
                horizon = max(8, 2 * (8 - visible - 1))
            if ahead < 0 and 0 < edge <= horizon and low <= 0 and self.chat_container.__dict__.get("_adaptive_rows"):
                # 贴到顶端后无法再通过调整滚动条抵消上方高度差，提前完成第一组的排版。
                indices = range(0, edge)
                if (
                    edge >= 2
                    and self.chat_container.__dict__.get("_scene_rows")
                    and 0 in self._batch_placeholders
                    and 1 in self._batch_placeholders
                    and self._message_batch[0]
                    and self._message_batch[0][0].get("role") == "user"
                    and self._message_batch[1]
                    and self._message_batch[1][0].get("role") == "assistant"
                ):
                    # 优先提交要经过宿主排版的第一张回复。下一拍仍先补同步气泡，布局位置不变。
                    indices = (1, 0, *range(2, edge))
            else:
                indices = range(edge + ahead, edge + (horizon + 1) * ahead, ahead)
        else:
            low = distance = 0
            indices = range(vp_start, vp_end + 1)
        # 同一次输入的相邻问题和回复共用一次布局提交，槽位仍逐个按当前索引查找。
        group = scrolling and getattr(self.__dict__.get("chat_container"), "_retained_handoff", False)
        if group and not any(i in self._batch_placeholders for i in indices):
            return 0
        with _defer_placeholder_layout(self) if group else contextlib.nullcontext():
            return self._restore_history_slots(indices, ahead, deadline, low, distance)

    def _restore_history_slots(self, indices, ahead, deadline, low, distance):
        restored = 0
        for batch_idx in indices:
            ph = self._batch_placeholders.get(batch_idx)
            if ph is None:
                continue
            if batch_idx >= len(self._batch_cards) or self._batch_cards[batch_idx] is not None:
                continue
            if batch_idx >= len(self._message_batch) or not self._message_batch[batch_idx]:
                continue
            # [T29] 活性守卫：dict 里的占位 wrapper 可能已被 deleteLater 析构，
            # 对已删除 C++ 对象调 indexOf 会抛 RuntimeError，进而中断整轮重建。
            if not self._is_widget_alive(ph):
                continue
            if ahead and (ph.__dict__.get("_history_span") or ph.y() >= low + distance or ph.y() + ph.height() <= low):
                break
            scene = self.chat_container.__dict__.get("_session_scene")
            if scene is not None and scene.defer(self, batch_idx, ph):
                continue
            anchor = self.chat_layout.indexOf(ph)
            if anchor < 0:
                continue
            # 直接定位和场景回放也不能无限同步建卡。保留回放快速补齐相邻
            # 问答的机会，但慢卡超过一帧的一半时先归还事件循环。
            if restored and time.perf_counter() >= deadline:
                # 下一拍重新取视口，只恢复用户届时还看得见的占位。
                self._scroll_sync_timer.start(16)
                break
            with _defer_placeholder_layout(self):
                self._render_message_to_card(
                    self._message_batch[batch_idx : batch_idx + 1],
                    batch_offset=batch_idx,
                    anchor_layout_index=anchor,
                )
            restored += 1
            if ahead:
                # 用户气泡不需要 Servo。一次预取可以跨过它，直到提交一张网页。
                if (
                    not getattr(self.__dict__.get("chat_container"), "_servo_history_frames", False)
                    or self._message_batch[batch_idx][0].get("role") != "user"
                    or time.perf_counter() >= deadline
                ):
                    break
        if restored:
            # 懒队列和同步建卡混合时按实况对账，每轮只遍历一次全表。
            self._recount_rendered_cards()
        return restored

    def _schedule_restore_continuation(self) -> None:
        # 空闲补卡和贴底校准本身也会预约 500 ms 回收。用同一个计时器提前到
        # 下一帧，避免每补一张又等半秒。新滚动会推迟它，隐藏或切会话会取消它。
        if (timer := self.__dict__.get("_virtual_scroll_timer")) is not None:
            timer.start(16)

    def _restore_pending_placeholder_batches(self, pending_restore: list[tuple[int, int]]) -> int:
        """静止后也分拍补建，下一拍重新读取当前视口，不保留已过期的布局位置。"""
        restored = 0
        deadline = time.perf_counter() + _IDLE_RENDER_BUDGET_S
        for batch_idx, anchor in pending_restore:
            if batch_idx >= len(self._message_batch) or not self._message_batch[batch_idx]:
                continue
            if restored and time.perf_counter() >= deadline:
                self._schedule_restore_continuation()
                break
            with _defer_placeholder_layout(self):
                self._render_message_to_card(
                    self._message_batch[batch_idx : batch_idx + 1],
                    batch_offset=batch_idx,
                    anchor_layout_index=anchor,
                )
            restored += 1
        if restored:
            self._recount_rendered_cards()
        return restored

    def _layout_index_for_batch(self, batch_index: int) -> int:
        """按消息批次归属计算布局插入点，供占位丢失时恢复使用。

        占位正常时其实时布局位置最准确。占位失效后，收集阶段的布局索引已过期，
        不能直接复用。此时按存活卡片和其他占位的 ``_message_index`` 找到下一个
        批次，避免恢复卡片落到原问题之前或列表末尾。
        """
        placeholder_owners = {widget: idx for idx, widget in self._batch_placeholders.items()}
        for layout_index in range(self.chat_layout.count()):
            item = self.chat_layout.itemAt(layout_index)
            widget = item.widget() if item else None
            if widget is None:
                continue
            owner = placeholder_owners.get(widget, getattr(widget, "_message_index", None))
            if isinstance(owner, int) and owner > batch_index:
                return layout_index
            if owner is None and getattr(widget, "role", None) not in (None, "welcome"):
                # 无批次归属的存活卡只可能来自实时追加（新消息卡尚未登记批次），
                # 它们恒在尾部：任何批次都不得插到它们之后，否则流式卡会跑到
                # 对应问题卡之上。
                return layout_index
        return self.chat_layout.count()

    def _recycle_out_of_view_batches(self):
        """回收超出可视缓冲区范围的批次UI，只保留数据，节省内存
        同时确保当前可视范围内的批次都已经懒渲染完成

        防闪烁设计：
        - 回收前记录滚动位置，回收上方卡片后补偿偏移量，防止视口跳动
        - 使用 delete_widgets_from_layout 立即从布局移除，避免延迟导致高度突变
        - 跳过当前流式输出中的卡片

        🐛 配额修复：保留范围改用**真实视口**（见 `_viewport_batch_range`）而非
        加载窗口（``_visible_batch_start/_visible_batch_end``）。后者加载完恒等于
        ``[len-12, len]``，会让保留区间覆盖整张表 —— 回收范围恒为空、配额淘汰
        也永远找不到候选（20 批以内的会话尤其明显：全表都被判为「附近」）。
        """
        if (
            self.__dict__.get("_is_destroyed")
            or self.__dict__.get("_chat_page_hidden")
            or self._is_virtual_recycling
            or not self._batch_cards
        ):
            return
        # 🐛 跳转/历史加载期间禁止回收：`_load_history_to_index` 会把目标批次
        # prepend 到布局顶部，而此刻视口往往仍在消息列表底部 —— 新批次连同
        # 目标批次全落在「视口外」，回收器立刻把它们拆掉（真机日志：跳转瞬间
        # 连着几个「回收 8 个离屏批次」→ 随后 `Card not found after history
        # load, index=0` → 落点放弃 → 视口留在底部，用户看到「死活跳不过去」）。
        #
        # 判据用「加载中 + 跳转收敛链未完成」而非单纯时间窗：分批加载是
        # 100ms/拍 的异步链，时长随目标距离变化，固定窗口不可靠。
        if self._is_loading_history_batches or self._is_jump_in_flight():
            return

        self._is_virtual_recycling = True
        try:
            # [计数自愈] 滚动/回收/懒渲染的公共汇合点：切会话/清空聊天区把
            # 计数归零后，懒队列可能根本不产生增量记账（卡片已 _lazy_rendered，
            # 甚至根本不走懒队列）。这里是每次滚动必进的入口（不像
            # _recycle_lru_batches 要计数 >quota 才被调度、其内部 0 计数校准
            # 因此永远没机会执行），先按实况校准一次，配额淘汰才能重新启动。
            if self._rendered_card_count == 0:
                self._recount_rendered_cards()
                if self._rendered_card_count:
                    logger.debug(f"[render-quota] recount: 0 -> {self._rendered_card_count} (out-of-view)")
            # 计算可视缓冲区范围（基准 = 屏幕可见批次，不是加载窗口）
            buffer_batches = self._incremental_visible_batch_count * self._virtual_scroll_buffer
            vp_start, vp_end = self._resolve_viewport_range()
            active_start = max(0, vp_start - buffer_batches)
            active_end = vp_end + 1 + buffer_batches
            # 空闲预备的最后一轮要保留到首次输入。不能在预取结束后立即拆掉它。
            if (
                self.__dict__.get("_history_seed_token") is not None
                and self.chat_container.__dict__.get("_scene_replay")
                and self._is_view_at_bottom()
            ):
                active_start = max(0, active_start - 2 * self.chat_container.__dict__.get("_seed_reserve", 0))

            # 第一步：确保当前激活范围内所有卡片都已经懒渲染完成
            lazy_render_count = 0
            rendered_delta = 0
            deadline = time.perf_counter() + _IDLE_RENDER_BUDGET_S
            # 首屏优先。超过一拍时重新取视口，避免用户反向滚动后仍在渲染旧邻域。
            active = range(active_start, min(active_end, len(self._batch_cards)))
            for batch_idx in sorted(active, key=lambda idx: max(0, vp_start - idx, idx - vp_end)):
                if batch_idx >= len(self._batch_cards):
                    continue
                cards = self._batch_cards[batch_idx]
                if not cards:
                    continue
                for card in cards:
                    if isinstance(card, MessageCard) and not getattr(card, "_lazy_rendered", True):
                        card.ensure_rendered()
                        if not card._lazy_rendered:
                            continue  # 隐藏页等待 showEvent，不为没有进展的卡片续拍。
                        lazy_render_count += 1
                        # 🐛 配额计数归属：这里补渲染出的 viewer 必须计入
                        # _rendered_card_count，否则配额被永久低估 →
                        # _recycle_lru_batches 恒判「未超限」→ 淘汰链一次都不跑
                        # （真机日志：渲染 26 页而计数只有 2）。可见性门控
                        # （_render_deferred）会让 ensure_rendered 空转，
                        # 故按渲染后实际持有的网页数记账。
                        rendered_delta += _rendered_web_pages(card)
                        if time.perf_counter() >= deadline:
                            break
                if lazy_render_count and time.perf_counter() >= deadline:
                    break
            if rendered_delta > 0:
                self._sync_global_rendered_pages(self._rendered_card_count + rendered_delta)
            if lazy_render_count and time.perf_counter() >= deadline:
                self._schedule_restore_continuation()
                return

            # ── 第 1.5 步：重建视口附近的已回收批次（占位死区修复）──
            # 上翻穿过「已回收批次」的等高空白占位区时没有任何重建触发点：
            # _load_more_history_batches 只 prepend _visible_batch_start 之上的
            # 未加载批次（占位批次 index ≥ _visible_batch_start 永远不在其范围）；
            # 上面的 ensure_rendered 只处理 _batch_cards 非空的批次。结果视口
            # 落进占位区即一片永久空白。这里对激活范围内有占位的批次原位重建
            # （数据仍在 _message_batch），恢复「视口邻域必有内容」。
            #
            # ⚠️ 窗口刻意**窄于**保留圈（`_restore_window_batches` vs
            # `_virtual_buffer_batches`）：若与保留圈同宽，落在圈内但视口外的批次
            # 会被「第二步卸载 → 本步重建」无限对拆（T42）。窄窗口保证只有视口
            # 真正邻域立即有内容，圈内其余批次保持占位（视口移动时才被唤醒），
            # 从而让 LRU 淘汰器留有候选、内存上限不被架空。
            # 两侧按各自的卡片高度预建，短消息一侧的批数不扩张到长回复一侧。
            above, below = self._restore_batch_margins(vp_start, vp_end) if self._batch_placeholders else (0, 0)
            _restore_start = max(0, vp_start - above)
            _restore_end = vp_end + 1 + below
            pending_restore = []
            for batch_idx in range(_restore_start, _restore_end):
                if batch_idx >= len(self._batch_cards) or self._batch_cards[batch_idx] is not None:
                    continue
                if batch_idx >= len(self._message_batch) or not self._message_batch[batch_idx]:
                    continue
                ph = self._batch_placeholders.get(batch_idx)
                if ph is None:
                    # 占位安装失败的批次高度为 0，视口不会落在其上
                    continue
                # [T29] 活性守卫（本函数头号根因点）：占位 wrapper 被 deleteLater
                # 析构后仍留在 dict 里，indexOf 对已删 C++ 对象抛 RuntimeError →
                # 整轮回收被异常中断 → 离屏卡片永不回收 → WebEngine renderer 堆积。
                # 范式与下方回收段 `_is_widget_alive(card)` 一致。
                if not self._is_widget_alive(ph):
                    continue
                anchor = self.chat_layout.indexOf(ph)
                if anchor < 0:
                    continue
                if (
                    (batch_idx < vp_start or batch_idx > vp_end)
                    and (body := self.__dict__.get("chat_container")) is not None
                    and body.__dict__.get("_session_rows")
                    and (scene := body.__dict__.get("_session_scene")) is not None
                    and scene.can_stay_parked(self, batch_idx, ph)
                ):
                    # 会话已经保存原像素。只跳过空闲邻域预建，视口重建与导航仍走原路径。
                    continue
                pending_restore.append((batch_idx, anchor))
            if pending_restore:
                # ⚠️ 这里刻意**不做**锚点几何补偿（T42 撤除）。
                # 历史实现：捕获视口顶 widget 的 y，重建后 `setValue(value + Δ)`
                # 把同一 widget 拉回同一 y。实测这条路是「一滚到底就自动弹到顶」
                # 的直接成因 —— 回调在 `singleShot(0)` 执行时读到的是**中间态几何**：
                # 重建后布局尚未跑完，新插入 widget 的 y 仍是 0（实测 4500 → 0，
                # Δ=-4500 → setValue(0) 一脚踹到顶部）；随后几拍里 y 又从 6452
                # 单调降到 5412，回调落在哪一拍纯看事件循环时序（实测落在 5412，
                # Δ=+912）。稳定值 4500 只在布局收敛后才出现，此时补偿早已执行。
                #
                # 正确性来源已由「高度守恒」接管：
                #   - 回收侧 `_install_batch_placeholder` 用实高 H 建等高占位
                #   - 重建侧 `_apply_placeholder_height` 把 H 还给新卡片
                #   - `_take_batch_placeholder` 保证 layout index 原位归还
                # 三者叠加使整趟回收→重建的几何**恒等**，无需任何滚动补偿。
                # 卡片真实高度与占位的差值由 `_on_message_card_height_changed`
                # 的单卡增量补偿处理（那条路径读的是稳定几何，语义也不同）。
                _restore_t0 = time.perf_counter()
                # 首拍优先填满可见区，随后再补上下缓冲区。相同距离保留文档顺序。
                pending_restore.sort(key=lambda slot: max(0, vp_start - slot[0], slot[0] - vp_end))
                restored = self._restore_pending_placeholder_batches(pending_restore)
                logger.debug(
                    f"[virtual-scroll] 原位重建 {restored} 个视口附近占位批次 "
                    f"cost={(time.perf_counter() - _restore_t0) * 1000:.1f}ms"
                )

                # 恢复已消耗本拍的布局预算，回收推到下一拍，重新读取视口。
                if restored and time.perf_counter() >= deadline:
                    self._schedule_restore_continuation()
                    return

            # 跟随到底时，远处的聊天页无需等到填满 8 批。非共享画布没有暂停帧的信号。
            # 沿用预建边界，防止停滚后的下一拍又重建同一页。
            if vp_end == len(self._batch_cards) - 1 and not self.__dict__.get("_is_streaming"):
                above, _ = self._restore_batch_margins(vp_start, vp_end)
                for idx in range(vp_start - above - 1, active_start - 1, -1):
                    if any(
                        getattr(viewer, "_frames_paused", False) is True
                        or (
                            getattr(viewer, "_canvas_candidate", False) is True
                            and (above == 0 or getattr(viewer, "_shared_canvas", None) is False)
                            and getattr(viewer, "_remote", None) is False
                        )
                        for card in self._batch_cards[idx] or ()
                        if (viewer := getattr(card, "viewer", None)) is not None
                    ):
                        active_start = idx + 1
                        # 流式新卡可能尚未计入配额，卸下旧页之前按实况校准。
                        self._recount_rendered_cards()
                        break
            recycled_count = self._recycle_outside_buffer(active_start, active_end, (vp_start, vp_end))
            if recycled_count or lazy_render_count:
                logger.debug(
                    f"[virtual-scroll] 懒渲染 {lazy_render_count}，回收 {recycled_count} 个离屏批次（含数据清理）"
                )
        finally:
            self._is_virtual_recycling = False

        # 上一拍可能因 viewer 高度未落定而跳过离屏卡。空闲拍即使没有新建卡也要复核配额。
        if self._rendered_card_count > self._effective_max_rendered_cards():
            self._recycle_lru_batches()

    def _reuse_before_internal_reply(self):
        """连续来信建页前先腾出已滚离视口的旧页，避免先创建整批文档再被动淘汰。"""
        batches = self.__dict__.get("_batch_cards")
        if not batches or len(batches) < 3 or self.__dict__.get("_is_virtual_recycling"):
            return
        if (
            self.__dict__.get("_is_destroyed")
            or self.__dict__.get("_chat_page_hidden")
            or self._is_loading_history_batches
            or self._is_jump_in_flight()
            or not self._should_follow_bottom()
            or not self._is_view_at_bottom()
        ):
            return
        from ..servo_view import chat_servo_owner
        from ..webview_pool import WebViewPool

        pool = WebViewPool.get_instance()
        owner = chat_servo_owner(self.chat_container)
        if owner is None or not pool.enabled or pool.can_reuse_chat(owner):
            return
        start, end = self._resolve_viewport_range()
        if start <= 0 or end != len(batches) - 1:
            return
        self._is_virtual_recycling = True
        try:
            self._recount_rendered_cards()
            self._recycle_outside_buffer(start, len(batches), (start, end), reuse=True)
        finally:
            self._is_virtual_recycling = False

    def _recycle_outside_buffer(
        self, active_start: int, active_end: int, vp_range: tuple[int, int], *, reuse: bool = False
    ) -> int:
        """同一轮回收共用替换前的视口范围，避免按新旧控件共存时的临时高度计算距离。"""
        with _defer_placeholder_layout(self):
            recycled_count = 0
            recycled_card_ids = set()
            # 真正的 cleanup/deleteLater 在收集后才执行，同时限制数量，单批内保持高度守恒。
            deadline = time.perf_counter() + _QUOTA_UNLOAD_BUDGET_S
            more = stale = False

            batches = self._batch_cards
            above_widgets = []
            below_widgets = []
            above_removed_height = 0
            # 两侧都从远到近，最后归还池的视图最可能再次进入视口。
            for above, widgets in ((True, above_widgets), (False, below_widgets)):
                if more or stale:
                    break
                indices = (
                    range(max(0, active_start - 6) if reuse else 0, min(active_start, len(batches)))
                    if above
                    else range(len(batches) - 1, max(0, active_end) - 1, -1)
                )
                for batch_idx in indices:
                    if batch_idx >= len(batches):
                        break
                    cards = batches[batch_idx]
                    if not cards:
                        if cards is not None:
                            batches[batch_idx] = None
                        continue
                    # 未落定卡片的起步高度不足以维持阅读位置。
                    if self._batch_must_stay_loaded(batch_idx) or not self._batch_fully_rendered(cards):
                        continue
                    if recycled_count and (
                        len(recycled_card_ids) >= _IDLE_RECYCLE_CARD_LIMIT or time.perf_counter() >= deadline
                    ):
                        more = True
                        break
                    if reuse and not any(
                        getattr(getattr(card, "viewer", None), "_canvas_candidate", False) is True for card in cards
                    ):
                        continue
                    alive, height, first, overhead = _measure_recycled_batch(self, cards)
                    if alive:
                        if self._install_batch_placeholder(batch_idx, height, first, overhead):
                            if self.chat_container.__dict__.get("_servo_history_frames"):
                                self._retain_history_frame(batch_idx, alive)
                        elif reuse:
                            # 续轮同步借页必须高度守恒，不能摘下无法占位的卡片。
                            continue
                        elif above:
                            above_removed_height += height
                        widgets.extend(alive)
                        recycled_card_ids.update(map(id, alive))
                        # 摘下视图会清掉渲染标志，须先扣除配额。
                        self._decr_rendered_count(sum(_rendered_web_pages(card) for card in alive))
                        distance = float(self._batch_distance(batch_idx, vp_range))
                        for card in alive:
                            self._try_detach_card_viewer(card, distance_h=distance)
                    recycled_count += 1
                    if not _still_owns_batch(self, batches, batch_idx, cards):
                        # 原地重建批次也会使另一侧的范围和滚动补偿过期。
                        stale = True
                        break
                    batches[batch_idx] = None
                    if reuse:
                        break

            # ── 执行回收（从布局移除 + deleteLater）──
            if above_widgets:
                # 滚动位置补偿：回收上方卡片后，容器高度减少，需同步降低滚动值。
                # 占位安装成功时 above_removed_height 恒为 0（总高没变），
                # 此处是空操作；只在占位失败的降级路径才真的补偿。
                # 包 _programmatic_scroll()：程序补偿不得被记成用户滚离底部（T42）。
                scroll_bar = self.chat_scroll_area.verticalScrollBar()
                old_scroll = scroll_bar.value()
                delete_widgets_from_layout(above_widgets, self.chat_layout)
                if above_removed_height > 0 and not stale and batches is self._batch_cards:
                    with self._programmatic_scroll():
                        set_anchored_value(self.chat_scroll_area, max(0, old_scroll - above_removed_height))

            if below_widgets:
                delete_widgets_from_layout(below_widgets, self.chat_layout)

            # 从懒渲染队列中移除已回收的卡片，避免对已销毁的 widget 调用 ensure_rendered
            if recycled_card_ids:
                self._pending_lazy_cards = type(self._pending_lazy_cards)(
                    c for c in self._pending_lazy_cards if id(c) not in recycled_card_ids and self._is_widget_alive(c)
                )
                self._last_visible_card_ids -= recycled_card_ids
            if more:
                self._schedule_restore_continuation()
            return recycled_count

    # ── B4 温和层：WebEngine 并发页上限（T12 蓝图） ──

    def _try_detach_card_viewer(self, card, distance_h=None) -> bool:
        """尝试把卡片的 CodeWebViewer 摘下归还复用池（任何异常静默忽略）。

        `distance_h`：卡片所在批次到视口的距离（单位≈屏）。分级策略（T-021）：
        - near (2.0, 3.0]：必进池（池满时 pop(0) 淘汰最旧，保住最近的可回滚）；
        - middle (3.0, 6.0]：池未满才接收，满则拒绝（调用方销毁）；
        - far > 6.0：不入池，直接销毁；
        - None（隐式 detach，无距离上下文）：按 middle 处理。
        """
        fn = getattr(card, "detach_viewer", None)
        if fn is None:
            return False
        try:
            from ..webview_pool import MAX_IDLE_PER_BUCKET, WebViewPool

            viewer = getattr(card, "viewer", None)
            light = bool(getattr(viewer, "_light_skeleton", False))
            pool = WebViewPool.get_instance()
            if distance_h is not None:
                if distance_h > 6.0:
                    self._bump_detach("far")
                    return False
                if distance_h > 3.0:
                    if pool.size(light) >= MAX_IDLE_PER_BUCKET:
                        self._bump_detach("middle_reject")
                        return False
                    self._bump_detach("middle")
                else:
                    self._bump_detach("near")
            else:
                if pool.size(light) >= MAX_IDLE_PER_BUCKET:
                    self._bump_detach("implicit_reject")
                    return False
                self._bump_detach("implicit")
            ok = bool(fn())
            self._bump_detach("pooled" if ok else "detach_false")
            if not ok:
                # 观测：池化为什么没发生（release=0 时靠这行定位）
                logger.debug(
                    f"[pool-detach] 未池化 role={getattr(card, 'role', None)} "
                    f"streaming={getattr(card, '_streaming', None)} "
                    f"lazy_rendered={getattr(card, '_lazy_rendered', None)} "
                    f"viewer={type(getattr(card, 'viewer', None)).__name__}"
                )
            return ok
        except Exception as _e:
            logger.debug(f"[pool-detach] 异常：{_e!r}")
            return False

    def _bump_detach(self, key: str) -> None:
        """T-021 回收分档计数（near/middle/far/拒绝/入池）。"""
        stats = self.__dict__.get("_detach_stats")
        if stats is None:
            stats = {}
            self.__dict__["_detach_stats"] = stats
        stats[key] = stats.get(key, 0) + 1

    def _batch_fully_rendered(self, cards: list) -> bool:
        """批次内所有存活卡片是否都已完成懒渲染**且高度已落定**。

        🐛 为什么不能只看 `_lazy_rendered`：该标记在 viewer **创建完成**时就置
        True，而 viewer 的真实高度要等 JS 渲染完异步上报（CodeWebViewer 数百 ms，
        纯 Qt 渲染器一拍）。这段窗口里 `card.height()` 仍是起步值（40px 级）。

        按这个高度装等高占位 = 把失真高度钉进布局。实测链路（探针
        tests/debug/vscroll_placeholder_stale_height_repro.py，
        tests/debug/verify_recycle_skips_stale_height.py）：

            1. `_recycle_out_of_view_batches` 第 1 步给视口 ±8 批全部
               ensure_rendered（`_lazy_rendered` 立刻 True，高度仍 40）
            2. 渲染计数超配额 → 下一帧 `_recycle_lru_batches` 淘汰距视口 >2 的
               批次 —— 正好是刚建好的 ±3~±8
            3. 本守卫原判据通过 → 占位高度取 40/张
            4. 用户滚回该区 → 重建 pin 到 40 → viewer 落高 800/张
               → 视口内容整体位移数千 px（「滚轮乱跳」的直接成因）

        所以判据必须包含「高度已落定」。落定条件（任一不满足即视为未落定）：
        - 不在流式高度追踪中（`_stream_height_tick` 未激活）：追踪期间高度每拍
          都在改，此刻量到的值下一拍就作废
        - 不在 resize preview 中：该模式下高度只记 `_pending_viewer_height`，
          viewer 自身高度停在旧值
        - `_last_applied_viewer_height` 已离开起步值 40
        - viewer 当前高度与已应用高度一致（±2px 噪声死区）

        代价：刚渲染完还没落高的批次会被保留（多留几张卡一小会儿）。它们不占
        额外内存（viewer 已建好），下一次回收周期高度落定后自然可卸。
        """
        for card in cards or []:
            if not isinstance(card, MessageCard) or not self._is_widget_alive(card):
                continue
            if not getattr(card, "_lazy_rendered", False):
                return False
            # 高度落定判定内聚在卡片侧（它才分得清 CodeWebViewer / 纯 Qt 渲染器 /
            # user 气泡三条高度语义完全不同的路径）。
            probe = getattr(card, "is_layout_height_settled", None)
            if probe is None or not probe():
                return False
        return True

    def _retain_history_frame(self, batch_idx, cards):
        from ..history_frame import HistoryFrame

        frame = HistoryFrame.capture(cards, self._message_batch[batch_idx])
        if frame is not None:
            frame.store(self._batch_placeholders[batch_idx])
        if self.chat_container.__dict__.get("_session_replay"):
            from ..session_scene import capture_card, remember_card

            remember_card(self, batch_idx, capture_card(self, batch_idx, cards, frame))

    def _unload_batch(self, batch_idx: int, force: bool = False) -> int:
        """卸载一个批次的 UI（释放 WebEngine renderer），保留 _message_batch 数据。

        可复用视图归还池，其余视图随卡片销毁并释放自己的 Servo 进程。

        Args:
            batch_idx: 批次索引

        Returns:
            布局实际丢失的**净**高度（用于滚动补偿）。安装等高占位成功时为 0
            —— 总高度没变，无需补偿，也就不会与滚底重试链相互拉扯。
        """
        if not (0 <= batch_idx < len(self._batch_cards)):
            return 0
        batches = self._batch_cards
        cards = batches[batch_idx]
        if not cards or self._batch_must_stay_loaded(batch_idx):
            return 0
        # 含未渲染卡的批次默认整批跳过：高度失真 + 不占配额（见 _batch_fully_rendered）。
        # [T-006] force=True 用于「远离视口的超配额批次」：部分渲染的卡同样持有
        # renderer（占内存），不卸则配额永远收敛不了；占位按当前实高建，重建时
        # 由 _on_message_card_height_changed 的 delta 补偿吸收差额。
        # 落定判定只算一次：force=True 是硬配额热路径，下面还要复用。
        try:
            settled = self._batch_fully_rendered(cards)
        except RuntimeError, TypeError:
            settled = False
        if not force and not settled:
            return 0
        # [MEM] 计数入口态：detach 前先记下本批已渲染卡数。detach 会把池化
        # 成功的卡置 _lazy_rendered=False（message_card 侧正确语义），若在
        # detach 后再统计，池化成功 = 计 0 = 漏减（实测 8 批 4 池化，记账 8
        # 对实况 4）→ 计数虚高 → 配额过早触发过度回收。
        rendered_in_batch = sum(_rendered_web_pages(c) for c in cards if self._is_widget_alive(c))
        alive_cards, removed_h, first_index, overhead = _measure_recycled_batch(self, cards)
        measured_h = removed_h

        # 🐛 未落定批次的高度兜底（低配机「卡片缩成一条」的直接成因）：
        # 硬配额链对未完全渲染的批次 force=True 卸载（T-006：不卸则配额收敛
        # 不了），但此时 viewer 还停在起步 40px，card.height() 只是起步值。
        # 按它装占位 = 容器总高在卸载瞬间塌陷；低配机 WebEngine 首报慢，
        # 这个窗口可达数秒，用户看到的就是「卡片消失/缩成一条，过一会儿
        # 才长回来」。
        # 只在「实测确实等于起步值」时用估算：部分落定的多卡批次已有可信
        # 实测，整批取 max(实测, 估算) 会被文本量估算反向抬高。
        _startup_h = 40 * len(alive_cards) + self._batch_slot_gap(len(alive_cards))
        if not settled and removed_h <= _startup_h:
            try:
                _est_h = self._estimate_batch_height(self._message_batch[batch_idx])
            except RuntimeError, IndexError, TypeError:
                _est_h = 0
            if _est_h > removed_h:
                removed_h = _est_h

        frame = None
        if settled and getattr(self.__dict__.get("chat_container"), "_servo_history_frames", False):
            from ..history_frame import HistoryFrame

            frame = HistoryFrame.capture(alive_cards, self._message_batch[batch_idx])
        scene_item = None
        if settled and getattr(self.__dict__.get("chat_container"), "_session_replay", False):
            from ..session_scene import capture_card

            scene_item = capture_card(self, batch_idx, alive_cards, frame)
        # ── 第二步：高度已记录，安全摘下 WebView 归还复用池 ──
        for card in alive_cards:
            self._try_detach_card_viewer(card)

        placeholder_ok = False
        if alive_cards:
            delete_widgets_from_layout(alive_cards, self.chat_layout, call_cleanup=True)
            if not _still_owns_batch(self, batches, batch_idx, cards):
                return 0
            # 🐛 等高占位优先：总高度不变 → 调用方无需补偿，也就不会与
            # _ensure_at_bottom 的重试链相互拉扯。失败则回退旧的补偿行为。
            placeholder_ok = self._install_batch_placeholder(batch_idx, removed_h, first_index, overhead)
            if placeholder_ok:
                if frame is not None:
                    frame.store(self._batch_placeholders[batch_idx])
                if scene_item is not None:
                    from ..session_scene import remember_card

                    remember_card(self, batch_idx, scene_item)
        # 估算占位比实测高：仅当批次在视口**上方**时补 value（否则下方内容
        # 会整体下移）。视口下方留高不影响当前阅读，滚到时再自然落位。
        extra_h = removed_h - measured_h
        if placeholder_ok and extra_h > 0:
            try:
                vp_range = self._resolve_viewport_range()
            except AttributeError, RuntimeError, TypeError:
                vp_range = None
            if vp_range is not None and batch_idx < vp_range[0]:
                try:
                    bar = self.chat_scroll_area.verticalScrollBar()
                    with self._programmatic_scroll():
                        set_anchored_value(self.chat_scroll_area, bar.value() + extra_h)
                except AttributeError, RuntimeError:
                    pass
        # 占位成功 = 布局没丢高度 → 返回 0，调用方的 setValue(value - 0) 成为空操作
        net_removed_h = 0 if placeholder_ok else removed_h
        # 🛡️ B9：只置 _batch_cards=None（卸载 UI），保留 _message_batch 数据
        if not _still_owns_batch(self, batches, batch_idx, cards):
            return 0
        batches[batch_idx] = None
        # [T23 改动3] UI 卸载 = 卡片离场，节点定位结构变化
        # [T23 改动2] 剔除已卸载卡的 id（防 id() 地址复用误判「已在视口」）
        self._last_visible_card_ids -= {id(c) for c in alive_cards}
        # 只减已渲染的卡数（_rendered_card_count 语义 = 已渲染未卸载）
        # rendered_in_batch 已在入口态（detach 前）统计，此处不再重算
        self._decr_rendered_count(rendered_in_batch)
        return net_removed_h

    def _viewport_batch_range(self) -> Optional[tuple]:
        """屏幕**可见**的批次索引闭区间 ``(start, end)``；几何不可用时返回 None。

        🐛 不要用 ``_visible_batch_start/_visible_batch_end`` 代替：那两个字段
        是「已加载的批次窗口」（加载完恒为最后 ``_initial_visible_batch_count``
        批），不是「用户此刻看到的批次」。把加载窗口当可视区，会让长对话里
        保留区间覆盖整张表 —— 回收范围恒为空、配额淘汰找不到候选，20 批以内的
        会话更是全表被判「附近」，内存只增不减。

        占位（已卸载批次留的等高空白）也参与扫描：它同样占据视口高度，只看
        存活卡片会漏掉「批次已卸载但仍在屏幕上」的位置。

        [#viewport-scan] 薄包装：滚动拍内优先复用 `_scan_chat_layout_once` 的
        快照（``self._last_layout_scan``，仅在 `_sync_visible_cards_on_scroll`
        调用期间存在，同拍有效）；快照缺位（拍外 timer / 回收链路径、未跑
        ``__init__`` 的测试桩）时自行遍历兜底，四个消费方语义不变。
        """
        try:
            scan = self._last_layout_scan
        except AttributeError, RuntimeError:
            # 未跑 __init__ 的 PyQt `__new__` 桩：未初始化属性访问抛 RuntimeError
            scan = None
        if scan is not None:
            return scan["rng"]

        try:
            scroll_area = self.chat_scroll_area
            if scroll_area is None:
                return None
            viewport_top = scroll_area.verticalScrollBar().value()
            viewport_bottom = viewport_top + scroll_area.viewport().height()
        except Exception:
            return None

        visible: List[int] = []
        degenerate = True
        try:
            for _, top, height, idx in _chat_layout_geometry(
                self.chat_layout, viewport_top, viewport_bottom, self._batch_placeholders
            ):
                if idx is None:
                    continue
                if height > 0:
                    degenerate = False
                if top + height <= viewport_top or top > viewport_bottom:
                    continue
                visible.append(int(idx))
        except Exception:
            return None
        # 布局未就位（全部零高）/ 无批次与视口相交：退回加载窗口，保守但安全
        if not visible or degenerate:
            return None
        return (min(visible), max(visible))

    def _resolve_viewport_range(self, vp_range: Optional[tuple] = None) -> tuple:
        """解析可视批次区间，几何不可用时退回加载窗口（兜底不为空）。"""
        if vp_range is not None:
            return vp_range
        rng = self._viewport_batch_range()
        if rng is not None:
            return rng
        # 实时追加的回复在登记批次前没有 _message_index。长回复独占视口时，
        # 仍以最后一个历史批次为邻居，避免把所有已加载的占位都当成可见卡片。
        batches = self.__dict__.get("_batch_cards")
        if batches and self.__dict__.get("chat_layout") is not None:
            for i in reversed(range(self.chat_layout.count())):
                item = self.chat_layout.itemAt(i)
                widget = item.widget() if item is not None else None
                if widget is None or widget.isHidden():
                    continue
                if (
                    not isinstance(widget, MessageCard)
                    or widget._message_index is not None
                    or getattr(widget, "_is_welcome", False)
                ):
                    break
                if not widget.visibleRegion().isEmpty():
                    last = len(batches) - 1
                    return (last, last)
        return (self._visible_batch_start, max(self._visible_batch_start, self._visible_batch_end - 1))

    def _virtual_buffer_batches(self) -> int:
        """视口回收器的保留缓冲批数（`_recycle_out_of_view_batches` 第二步口径）。

        语义：距视口多远之外的批次可以**卸载**（卸载后只留等高占位）。

        未装配缓冲配置时（测试桩）退回 ±1：与历史保护口径一致，避免保护范围
        误缩到 0 而把视口邻域判成可淘汰。
        """
        # ⚠️ 桩实例（`__new__` 未调 super().__init__）上访问 Qt 属性抛的是
        # RuntimeError 而非 AttributeError，两种都要吞。
        try:
            inc = int(self._incremental_visible_batch_count)
            buf = int(self._virtual_scroll_buffer)
        except AttributeError, RuntimeError, TypeError, ValueError:
            return 1
        value = inc * buf
        return value if value > 0 else 1

    def _restore_window_batches(self) -> int:
        """回收保护用较宽的一侧，避免预建的页面被同一轮卸载。"""
        return max(*self._restore_batch_margins(*self._resolve_viewport_range()))

    def _restore_batch_margins(self, vp_start: int, vp_end: int) -> tuple[int, int]:
        """翻阅时上下各预建 1.5 屏，停在末尾时保留上方一屏。"""
        limit = max(1, self._virtual_buffer_batches())
        # ⚠️ 必须严格小于保留圈：窗口 == 保留圈会重启 T42 对拆自激
        # （第二步卸载圈外 → 第 1.5 步重建圈内 → 圈内圈外边界每 0.5s 互殴）。
        # 保留圈（`inc × buffer` = 8×1 = 8）留 1 批余量给淘汰器做候选。
        limit = max(1, limit - 1)
        try:
            viewport_h = int(self.chat_scroll_area.viewport().height())
        except AttributeError, RuntimeError, TypeError, ValueError:
            viewport_h = 0
        if viewport_h <= 0:
            span_up = span_down = max(1, limit // 2)
        else:
            at_tail = vp_end == len(self.__dict__.get("_batch_cards") or ()) - 1
            need_px = viewport_h if at_tail else int(viewport_h * 1.5)
            # 密集来信整页高于视口时，留等高占位，避免同一离屏文档在空闲拍反复加载。
            batches = self.__dict__.get("_message_batch") or ()
            if (
                at_tail
                and 0 < vp_start <= len(batches)
                and any(isinstance(msg, dict) and msg.get("_subagent_quote") for msg in batches[vp_start - 1] or ())
                and (
                    self._batch_height_estimate(vp_start - 1) >= viewport_h
                    or (
                        vp_start >= 2
                        and any(
                            isinstance(msg, dict) and msg.get("_subagent_quote") for msg in batches[vp_start - 2] or ()
                        )
                        and self._batch_height_estimate(vp_start - 2) + self._batch_height_estimate(vp_start - 1)
                        >= viewport_h
                    )
                )
            ):
                need_px = 0
            # 上方：从 vp_start 向上累加
            span_up = 0
            acc = 0
            idx = vp_start - 1
            while idx >= 0 and acc < need_px and span_up < limit:
                acc += self._batch_height_estimate(idx)
                span_up += 1
                idx -= 1
            # 下方：从 vp_end 向下累加
            span_down = 0
            acc = 0
            idx = vp_end + 1
            total = len(getattr(self, "_batch_cards", []) or [])
            while idx < total and acc < need_px and span_down < limit:
                acc += self._batch_height_estimate(idx)
                span_down += 1
                idx += 1

        # 配额预算：视口外保留的已渲染卡数不得超过配额余额（上下共享）。
        # 保护带只按批数算时，小会话（批数 ≤ 保护带）会整段受保护 → 配额
        # 永不生效（实测 4 批 26 卡全部常驻）。按「离视口由近到远」纳入，
        # 预算用尽后更远的批次不再预建/保护。
        try:
            quota = int(self._effective_max_rendered_cards())
        except AttributeError, RuntimeError, TypeError, ValueError:
            quota = 0
        if quota > 0:
            batches = self.__dict__.get("_batch_cards") or []
            vp_cards = 0
            for idx in range(vp_start, vp_end + 1):
                if 0 <= idx < len(batches) and batches[idx]:
                    for card in batches[idx]:
                        try:
                            vp_cards += _rendered_web_pages(card)
                        except RuntimeError, TypeError:
                            pass
            budget = max(0, quota - vp_cards)
            used = 0
            keep_up = 0
            keep_down = 0
            for step in range(1, max(span_up, span_down) + 1):
                if step <= span_up:
                    idx = vp_start - step
                    cards = batches[idx] if 0 <= idx < len(batches) else None
                    n = 0
                    if cards:
                        for card in cards:
                            try:
                                n += _rendered_web_pages(card)
                            except RuntimeError, TypeError:
                                pass
                    if used + n <= budget:
                        used += n
                        keep_up = step
                    else:
                        span_up = min(span_up, step - 1)
                if step <= span_down:
                    idx = vp_end + step
                    cards = batches[idx] if 0 <= idx < len(batches) else None
                    n = 0
                    if cards:
                        for card in cards:
                            try:
                                n += _rendered_web_pages(card)
                            except RuntimeError, TypeError:
                                pass
                    if used + n <= budget:
                        used += n
                        keep_down = step
                    else:
                        span_down = min(span_down, step - 1)
            span_up = keep_up
            span_down = keep_down

        return span_up, span_down

    def _batch_height_estimate(self, batch_idx: int) -> int:
        """估一批占多少像素（重建窗口换算用）：卡片实高优先，占位次之，兜底 300。"""
        # ⚠️ 桩实例（`__new__` 未调 super().__init__）上访问 Qt/未定义属性抛的
        # 是 RuntimeError 而非 AttributeError，两种都要吞。
        try:
            cards = self._batch_cards[batch_idx]
        except AttributeError, RuntimeError, TypeError, IndexError:
            cards = None
        if cards:
            total = 0
            for card in cards:
                try:
                    total += max(0, int(card.height()))
                except RuntimeError, TypeError, ValueError:
                    continue
            if total > 0:
                gap = 0
                try:
                    gap = self._batch_slot_gap(len(cards))
                except AttributeError, RuntimeError, TypeError, ValueError:
                    gap = 0
                return total + gap
        try:
            ph = self._batch_placeholders.get(batch_idx)
            if ph is not None:
                return max(1, int(ph.height()))
        except AttributeError, RuntimeError:
            pass
        return 300

    def _batch_is_protected(
        self, batch_idx: int, vp_range: Optional[tuple] = None, restore_win: Optional[int] = None
    ) -> bool:
        """判断批次是否受保护（温和淘汰不碰）：
        - 视口邻域（`_restore_window_batches` 口径）
        - 包含当前流式输出助手卡片的批次
        - 欢迎卡片所在批次

        🐛 保护范围必须**等于第 1.5 步的重建窗口**，不能等于整个保留圈（T42）。

        历史：保护范围曾是「可视区 ±1」，而第 1.5 步重建窗口是「±8」，差区间
        （±2~±8）于是出现「LRU 说太远该卸 → 第 1.5 步说该建」的对拆，每 0.5s
        一轮永不收敛。

        反过来把保护范围扩到整个保留圈（±8）同样错：保留圈（17 批）比渲染配额
        （12 页）还大，淘汰器永远找不到候选 → 内存上限被架空（实机 rendered
        单调涨到 16/12）。

        正解是让保护范围**精确等于重建窗口**：重建窗口内的批次 LRU 不碰（卸了
        会被立刻建回），窗口外则允许淘汰（它们只持占位，滚过去时才重建）。

        [PERF] `restore_win`：重建窗口的调用方已经算过（`:func:`_recycle_lru_batches`
        逐批调用本方法），把它作为参数传进来，避免每批都重算一次
        `_restore_window_batches()`（它会从视口向两侧累加批次高度、逐卡调
        `card.height()`，B=40 时是 O(B×W×卡片数) 的 Qt 调用）。
        传 None 时保持旧行为自算（其余零散调用点无需改）。
        """
        if not (0 <= batch_idx < len(self._batch_cards)):
            return True
        cards = self._batch_cards[batch_idx]
        if not cards:
            return False
        # 与第 1.5 步的重建窗口同口径（距离 0 = 视口内）
        if restore_win is None:
            restore_win = self._restore_window_batches()
        if self._batch_distance(batch_idx, vp_range) <= restore_win:
            return True
        return self._batch_must_stay_loaded(batch_idx)

    def _batch_must_stay_loaded(self, batch_idx: int) -> bool:
        """正在接收回调的卡片和缺少重建数据的临时槽位必须保留。"""
        if self._batch_is_streaming_or_welcome(batch_idx):
            return True
        batches = self.__dict__.get("_message_batch")
        return batches is not None and (batch_idx >= len(batches) or not batches[batch_idx])

    def _batch_is_streaming_or_welcome(self, batch_idx: int) -> bool:
        """「绝对不淘汰」判据：含流式输出卡片或欢迎卡片。

        与 `_batch_is_protected` 的区别：不含「可视区 ±1」这一软保护。
        供温和淘汰的降级候选使用 —— 用户正在看的批次可以卸（重建代价远低于
        内存持续增长），但流式卡（卸了会中断渲染）与欢迎卡（独立缓存管理）
        任何情况下都不能碰。
        """
        if not (0 <= batch_idx < len(self._batch_cards)):
            return True
        cards = self._batch_cards[batch_idx]
        if not cards:
            return False
        if self._current_assistant_card is not None and self._current_assistant_card in cards:
            return True
        for card in cards:
            if getattr(card, "_is_welcome", False) or getattr(card, "_streaming", False) is True:
                return True
        return False

    def _batch_distance(self, batch_idx: int, vp_range: Optional[tuple] = None) -> int:
        """批次到**可视区**的距离（批次数，0 = 在视口内）。"""
        vp_start, vp_end = vp_range if vp_range is not None else self._resolve_viewport_range()
        if batch_idx < vp_start:
            return vp_start - 1 - batch_idx
        if batch_idx > vp_end:
            return batch_idx - (vp_end + 1)
        return 0

    def _effective_max_rendered_cards(self) -> int:
        """本窗口当前的并发渲染页配额（全局闸门 + 每窗口下限保护）。

        [PERF] 见 ``_MAX_GLOBAL_RENDERED_PAGES`` 处的说明：per-window 配额在
        多窗口下会线性放大内存占用。这里按「全局剩余配额」动态收缩本窗口上限，
        同时用保底值避免窗口被饿死。
        """
        try:
            others = max(0, memory_governor._global_rendered_pages - self._rendered_card_count)
            remaining = memory_governor._MAX_GLOBAL_RENDERED_PAGES - others
        except Exception:
            return self._max_rendered_cards
        return max(self._render_floor(), min(self._max_rendered_cards, remaining))

    def _render_floor(self) -> int:
        """每窗口保底页数（随存活窗口数与全局占用率动态收缩）。

        [MEM] 修复「保底值架空全局闸门」：原先保底是常量
        ``_MIN_RENDERED_CARDS_PER_WINDOW=6``，N 个窗口必然 N×6 页
        （8 窗口 = 48 页，实测每页 27-39MB → 1.3GB+），
        ``_MAX_GLOBAL_RENDERED_PAGES=32`` 形同虚设。

        现在保底取「全局闸门 / 存活窗口数」的公平份额；且当全局占用已超过
        闸门时压到 ``_MIN_RENDERED_CARDS_PER_WINDOW_FLOOR`` —— 这一条同时
        覆盖同窗口多对话页的场景（此时窗口数为 1，但累计页数同样会超标）。
        """
        try:
            n = max(1, len(window_registry.alive_window_instances()))
        except Exception:
            n = 1
        floor = min(
            memory_governor._MIN_RENDERED_CARDS_PER_WINDOW, max(1, memory_governor._MAX_GLOBAL_RENDERED_PAGES // n)
        )
        try:
            if memory_governor._global_rendered_pages >= memory_governor._MAX_GLOBAL_RENDERED_PAGES:
                floor = memory_governor._MIN_RENDERED_CARDS_PER_WINDOW_FLOOR
        except Exception:
            pass
        return max(memory_governor._MIN_RENDERED_CARDS_PER_WINDOW_FLOOR, floor)

    def _sync_global_rendered_pages(self, new_count: int) -> None:
        """把本窗口已渲染计数校准为 new_count，并同步增减全局闸门计数。

        所有「重算/清零」计数的地方都必须走这里，否则全局计数会漂移，
        进而让闸门误判（配额被永久占用 → 其他窗口被饿死）。
        """
        new_count = max(0, new_count)
        memory_governor.adjust_rendered_pages(new_count - self._rendered_card_count)
        self._rendered_card_count = new_count

    def _decr_rendered_count(self, n: int) -> None:
        """已渲染卡片数递减 n（卸载批次路径），同步全局闸门计数。"""
        if n <= 0:
            return
        self._sync_global_rendered_pages(self._rendered_card_count - n)

    def _recount_rendered_cards(self) -> None:
        """按当前批次持有的网页数校准本窗口及全局配额，与卸载前递减口径一致。"""
        actual = 0
        for cards in self._batch_cards:
            if not cards:
                continue
            for card in cards:
                try:
                    if self._is_widget_alive(card):
                        actual += _rendered_web_pages(card)
                except RuntimeError:
                    continue
        actual += self._kept_rendered_pages()
        self._sync_global_rendered_pages(actual)

    def _recount_rendered_after_lazy(self, reason: str) -> None:
        """[计数自愈] 懒渲染收口按实况校准计数，并在超配额时调度淘汰。

        切会话/清空聊天区会把 `_rendered_card_count` 归零
        （`_sync_global_rendered_pages(0)`），而后续懒渲染的增量记账可能
        恒 0（卡片重建时 `_lazy_rendered` 已置位）→ 「> quota 才调度」永不
        成立 → `_recycle_lru_batches` 里计数 0 的校准分支也永远没机会执行
        （死锁：离屏批次不卸载、viewer 不归还池）。懒渲染收口走一次即自愈。
        """
        before = self._rendered_card_count
        self._recount_rendered_cards()
        after = self._rendered_card_count
        if after != before:
            logger.debug(f"[render-quota] recount: {before} -> {after} ({reason})")
        if after > self._effective_max_rendered_cards():
            QTimer.singleShot(0, lambda: self._recycle_lru_batches())

    def _hard_quota_active(self) -> bool:
        """[T-006] 是否启用配额硬约束。

        只在真实窗口启用（有 chat_scroll_area 几何）；测试桩实例（``__new__``
        构造、未注入滚动区）自动回退旧策略，保持既有单测语义。
        环境变量 ``DRIFOX_RENDER_QUOTA_HARD=0`` 可一键回退。
        """
        try:
            if str(os.environ.get("DRIFOX_RENDER_QUOTA_HARD", "1")).strip() == "0":
                return False
        except Exception:  # noqa: BLE001
            pass
        return self.__dict__.get("chat_scroll_area") is not None

    def _schedule_quota_recheck(self, delay_ms: int) -> None:
        timer = self.__dict__.get("_quota_recheck_timer")
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self._recycle_lru_batches)
            self._quota_recheck_timer = timer
        if not timer.isActive() or timer.remainingTime() > delay_ms:
            timer.start(delay_ms)

    def _enforce_render_quota(self, quota: int) -> bool:
        """[T-006] 渲染配额硬约束：按「距视口由近到远」保留，超出配额一律卸载。

        与旧 LRU 链的差别：**不再把保留缓冲当卸载下限**。旧实现的降级循环有
        `if dist <= _buffer(16): break`，会话批次数 ≲ 视口批次 + 16 时最远批次
        距离恒 ≤16 → 淘汰永不执行（实测 24 批会话活跃页 22-27，配额仅 6）。

        规则：
        1. 视口内批次（dist=0）永不卸载；
        2. 含流式卡 / 欢迎卡 / 未完全渲染的批次不卸载（后者由懒队列补完后再进候选）；
        3. 其余批次按 dist 升序（近→远）累计，前 N 个留在配额内，超出全卸；
        4. 2 秒内卸载过的批次跳过（防「卸了立刻被滚回重建」的抖动）；
           若所有候选都在冷却期，本轮放弃，等下一拍。

        Returns:
            True = 新策略已处理（无论是否卸载）；False = 应回退旧策略。
        """
        if self._is_virtual_recycling or not self._batch_cards:
            return True
        # 加载与跳转尚未完成时，当前几何不能代表最终阅读位置。
        if self.__dict__.get("_is_loading_history_batches"):
            return True
        try:
            if self._is_jump_in_flight():
                return True
        except AttributeError, RuntimeError, TypeError:
            return True
        timer = self.__dict__.get("_virtual_scroll_timer")
        scrolling = timer is not None and timer.isActive()
        # 滚动防抖会被连续翻页反复续期。已有真实几何时可先回收远处已落高的卡，
        # 当前阅读位置、下一屏和还在排版的卡继续保留。
        vp_range = self._viewport_batch_range() if scrolling else self._resolve_viewport_range()
        if vp_range is None:
            return True
        # [T42 护栏] 重建窗口内的批次不卸：它们卸了会被第 1.5 步立刻建回，
        # 形成 0.5s 一轮的对拆自激。保护范围必须精确等于重建窗口。
        try:
            restore_win = int(self._restore_window_batches())
        except AttributeError, RuntimeError, TypeError, ValueError:
            restore_win = 0
        now = time.time()
        recent = self.__dict__.get("_recent_unload_at")
        if recent is None:
            recent = {}
            self.__dict__["_recent_unload_at"] = recent

        protected_cards = 0
        retry_in = float("inf")
        candidates = []  # (dist, batch_idx, rendered_n)
        waiting_for_height = False
        for idx, cards in enumerate(self._batch_cards):
            if not cards:
                continue
            try:
                rendered_n = sum(_rendered_web_pages(c) for c in cards if self._is_widget_alive(c))
            except RuntimeError, TypeError:
                rendered_n = 0
            if rendered_n <= 0:
                continue
            try:
                fully = self._batch_fully_rendered(cards)
            except RuntimeError, TypeError:
                fully = False
            waiting_for_height |= not fully
            dist = self._batch_distance(idx, vp_range)
            try:
                in_viewport = vp_range is not None and vp_range[0] <= idx <= vp_range[1]
                protected = (
                    in_viewport
                    or (restore_win > 0 and dist <= restore_win)
                    or (scrolling and not fully)
                    or self._batch_must_stay_loaded(idx)
                )
            except RuntimeError, TypeError:
                protected = True
            if protected:
                protected_cards += rendered_n
                continue
            cooldown = float(recent.get(idx, 0.0)) + 2.0 - now
            if cooldown > 0:
                protected_cards += rendered_n
                retry_in = min(retry_in, cooldown)
                continue
            candidates.append((dist, idx, rendered_n, not fully))

        self._quota_waiting_for_height = waiting_for_height
        budget = quota - protected_cards
        if budget < 0:
            budget = 0
        candidates.sort(key=lambda x: x[0])  # 近的先保留
        to_unload = []
        kept = 0
        for dist, idx, rendered_n, force in candidates:
            if kept + rendered_n <= budget:
                kept += rendered_n
                continue
            to_unload.append((dist, idx, force))
        logger.debug(
            f"[render-quota] hard-scan batches={len(self._batch_cards)} rendered={self._rendered_card_count}"
            f" quota={quota} protected={protected_cards} cand={len(candidates)}"
            f" unload={len(to_unload)} restore_win={restore_win} vp={vp_range}"
        )
        if protected_cards > quota and retry_in < float("inf"):
            self._schedule_quota_recheck(int(retry_in * 1000) + 1)
        if not to_unload:
            return True

        self._is_virtual_recycling = True
        removed_total = 0
        unloaded = 0
        started = time.perf_counter()
        try:
            for _dist, idx, force in reversed(to_unload):
                if self._rendered_card_count <= quota:
                    break
                if unloaded and time.perf_counter() - started >= _QUOTA_UNLOAD_BUDGET_S:
                    # 下一拍重新读取视口，用户转向后仍在屏内的批次可获保护。
                    self._schedule_quota_recheck(16)
                    break
                # [T-006 护栏] 视口内批次绝不卸载（理论上已进 protected，此处运行时证伪）
                if vp_range and vp_range[0] <= idx <= vp_range[1]:
                    logger.error(f"[render-quota] BUG 卸载视口批次 idx={idx} vp={vp_range}，已跳过")
                    continue
                try:
                    removed_total += self._unload_batch(idx, force=force)
                    recent[idx] = time.time()
                    unloaded += 1
                except RuntimeError, IndexError:
                    continue
            if removed_total > 0:
                try:
                    scroll_bar = self.chat_scroll_area.verticalScrollBar()
                    with self._programmatic_scroll():
                        set_anchored_value(self.chat_scroll_area, max(0, scroll_bar.value() - removed_total))
                except RuntimeError, AttributeError:
                    pass
        finally:
            self._is_virtual_recycling = False
        if unloaded:
            cost_ms = (time.perf_counter() - started) * 1000.0
            logger.info(
                f"[render-quota] hard-enforce unloaded={unloaded} "
                f"rendered={self._rendered_card_count}/{quota} cost={cost_ms:.1f}ms"
            )
            # 冷却表只保留仍在批次范围内的键，避免长期累积
            stale = [k for k in recent if k >= len(self._batch_cards)]
            for k in stale:
                recent.pop(k, None)
        return True

    def _recycle_lru_batches(self):
        """B4 温和层：并发页超限时按「距可视区最远优先」淘汰批次 UI。

        仅回收超过配额（见 _effective_max_rendered_cards）的部分；受保护批次跳过；
        每卸一批做滚动补偿（setValue(值 - removed_h)）防止视口跳动。
        """
        if self._is_virtual_recycling or not self._batch_cards:
            return
        # [MEM] 懒渲染消费路径可能漏更新计数（漏记方向恒偏低 → 配额恒判
        # 「未超限」→ 回收链空转，实验 10 实证），进配额判断前对「明显不一致」
        # 做一次实况校准：计数 0（漏记殆尽）或 > 批次总数（上限矛盾）。
        # 40 批实况扫描是微秒级，只在明显不一致时触发，不做每轮全量校准。
        if self._rendered_card_count == 0 or self._rendered_card_count > len(self._batch_cards):
            self._recount_rendered_cards()
        # 🐛 跳转/历史加载期间不淘汰：此时布局是中间态（目标批次刚 prepend、
        # 视口未移动），按视口算的「距离」会把目标批次判成最远优先淘汰 →
        # 跳转落点必然失败（真机日志：回收 8 批 → Card not found → 留在底部）。
        # 内存压力由 `_recycle_out_of_view_batches` 的同一守卫一起避让。
        if self._is_loading_history_batches or self._is_jump_in_flight():
            return
        # 计数校准：每 20 次调用按实况重算一次，抹平漏记路径造成的漂移
        # （漏记方向恒为「偏低」→ 配额失效，这条校准是兜底闸门）
        self._recycle_lru_call_count += 1
        if self._recycle_lru_call_count % 20 == 1:
            self._recount_rendered_cards()

        quota = self._effective_max_rendered_cards()
        if self._rendered_card_count <= quota:
            return

        # [T-006] 配额硬约束分支：真实窗口启用（桩实例自动回退旧策略）。
        # 与旧链的关键差别：不把保留缓冲当卸载下限，按距离就近保留到配额。
        # 开关 DRIFOX_RENDER_QUOTA_HARD=0 可一键回退到下面的旧逻辑。
        try:
            if self._hard_quota_active() and self._enforce_render_quota(quota):
                return
        except Exception as exc:  # noqa: BLE001 - 新策略异常不得阻断旧链
            logger.warning(f"[render-quota] hard-enforce 失败，回退旧策略: {exc}")

        # 可视区几何只解析一次，保护判定与距离计算共用（避免逐批反复扫布局）
        vp_range = self._resolve_viewport_range()
        # [PERF] 重建窗口同理：入口算一次传给每批，避免逐批重走
        # _restore_window_batches()（从视口向外累加批次高度 + 逐卡 height()，
        # B=40 时约 960 次 Qt 调用）。窗口内批次 LRU 不能碰，该值对整个
        # 候选扫描是常量。
        restore_win = self._restore_window_batches()

        self._quota_waiting_for_height = False
        # 候选：所有非空批次（跳过受保护），按距离降序（最远先淘汰）
        candidates = []
        fallback_candidates = []
        for idx, cards in enumerate(self._batch_cards):
            if not cards:
                continue
            # 未渲染批次不占渲染配额，淘汰它们计数不回落、纯白装失真占位 ——
            # 候选阶段直接过滤，避免 LRU 空转
            if not any(_rendered_web_pages(c) for c in cards if self._is_widget_alive(c)):
                continue
            if not self._batch_fully_rendered(cards):
                self._quota_waiting_for_height = True
                continue
            if self._batch_is_protected(idx, vp_range, restore_win):
                # 🐛 配额修复：保护区间按「真实视口 ±缓冲」算之后，小表（可见批次
                # 少 + 缓冲）仍可能把全部批次判为受保护 → 候选为空 → 计数永不
                # 回落。这里留一份「仅排除流式卡/欢迎卡」的降级候选，主候选耗尽
                # 而计数仍超配额时才启用（其下限见下方 T42 注释）。
                if self._batch_must_stay_loaded(idx):
                    continue
                fallback_candidates.append((self._batch_distance(idx, vp_range), idx))
                continue
            candidates.append((self._batch_distance(idx, vp_range), idx))
        candidates.sort(key=lambda x: x[0], reverse=True)
        fallback_candidates.sort(key=lambda x: x[0], reverse=True)

        self._is_virtual_recycling = True
        try:
            scroll_bar = self.chat_scroll_area.verticalScrollBar()
            removed_total = 0
            for dist, idx in candidates:
                if self._rendered_card_count <= quota:
                    break
                removed_h = self._unload_batch(idx)
                removed_total += removed_h
            # 降级：温和候选不足以回到配额内时，继续淘汰更远的批次。
            # 🐛 T42：下限必须**严格大于**视口回收器的保留缓冲 —— 它会对
            # active 区间（视口 ±缓冲）内的占位批次原位重建，卸了立刻被建回，
            # 形成 0.5s 一轮的对拆自激。历史实现的 `dist <= 0` 只挡住「视口内
            # 1 批」，把整个缓冲圈（±2~±8）都交给了两器互殴。
            if self._rendered_card_count > quota and fallback_candidates:
                _buffer = self._virtual_buffer_batches()
                for dist, idx in fallback_candidates:
                    if self._rendered_card_count <= quota:
                        break
                    if dist <= _buffer:
                        break  # 已触到视口回收器的保留范围：再卸会被它立刻重建
                    removed_h = self._unload_batch(idx)
                    removed_total += removed_h
            if removed_total > 0:
                try:
                    # 程序补偿，不得被记成用户滚离底部（T42）。
                    # 占位安装成功时 removed_h 恒为 0（见 _unload_batch），
                    # 这里只在占位失败的降级路径才真的动滚动值。
                    with self._programmatic_scroll():
                        set_anchored_value(self.chat_scroll_area, max(0, scroll_bar.value() - removed_total))
                except RuntimeError:
                    pass
                logger.debug(
                    f"[B4-recycle] 淘汰 {len(candidates)} 候选中的超限批次，"
                    f"_rendered_card_count={self._rendered_card_count}/{quota}"
                    f" (global={memory_governor._global_rendered_pages}/{memory_governor._MAX_GLOBAL_RENDERED_PAGES})"
                )
                # 观测：回收后并发页数与复用池占用（判断是否真的回收下来了）
                self._log_render_quota("recycle")
        finally:
            self._is_virtual_recycling = False

    def open_worktree_diff(self, patch: str, project_root) -> None:
        """在当前会话审阅工作树快照。"""
        from ...utils.diff_html import DiffHtmlGenerator

        html = DiffHtmlGenerator.generate_html_report(patch)
        show_diff_viewer(self, html, project_root=project_root)

    def _open_diff_viewer(self):
        """对比当前会话首次修改前的备份与工作目录中的文件。"""
        try:
            # 获取当前会话 ID
            session_id = self._current_session_id
            if not session_id:
                InfoBar.warning(
                    "提示",
                    "当前没有活动会话",
                    parent=TabManagerWindow.get_instance() or self.window(),
                    position=InfoBarPosition.TOP_RIGHT,
                )
                return

            # 从 ToolResources 获取当前会话的文件操作记录
            if not self.backend.tool_resources:
                InfoBar.warning(
                    "提示",
                    "工具执行器未初始化",
                    parent=TabManagerWindow.get_instance() or self.window(),
                    position=InfoBarPosition.TOP_RIGHT,
                )
                return

            from ...dependencies import file_operation_recorder

            file_recorder = file_operation_recorder.FileOperationRecorder(self.session_store)

            # 获取当前会话的所有文件操作
            operations = file_recorder.get_all_operations_for_session(session_id)

            if not operations:
                InfoBar.warning(
                    "提示",
                    "当前会话没有文件修改记录",
                    parent=TabManagerWindow.get_instance() or self.window(),
                    position=InfoBarPosition.TOP_RIGHT,
                )
                return

            from ..diff_report_task import DiffReportQueue

            if not hasattr(self, "_session_diff_reports"):
                self._session_diff_reports = DiffReportQueue(self)
            self._session_diff_reports.request(self, session_id, operations, working_tree=True)

        except ImportError as e:
            logger.error(f"[DiffViewer] 导入模块失败: {e}")
            InfoBar.warning(
                "错误",
                f"功能加载失败: {str(e)}",
                parent=TabManagerWindow.get_instance() or self.window(),
                position=InfoBarPosition.TOP_RIGHT,
            )
        except Exception as e:
            logger.exception(f"[DiffViewer] 打开差异查看器失败: {e}")
            InfoBar.warning(
                "错误",
                f"打开差异查看器失败: {str(e)}",
                parent=TabManagerWindow.get_instance() or self.window(),
                position=InfoBarPosition.TOP_RIGHT,
            )

    def _defer_destroy_enabled(self) -> bool:
        """[T-018] 销毁链延后开关：**默认关**（=1 启用）。

        默认关的原因：收益（setParent 24.4ms/12 卡）只在真实历史面板切换路径上
        可测，当前 driver 构造不出「大会话 + 滚动 + 切换 + 池命中率」的对照场景，
        未经实测的销毁时机变化不应默认生效。explore/review 用真实路径验证
        pool acquire/hit/miss 与白块时长后再决定是否翻转默认值。
        """
        try:
            return str(os.environ.get("DRIFOX_SWITCH_DEFER_DESTROY", "0")).strip() == "1"
        except Exception:  # noqa: BLE001
            return False

    def _finish_destroy_after_reveal(self, items: list) -> None:
        """[T-018] 下一帧完成脱树 + deleteLater + DeferredDelete 消费。

        这些 widget 已被 cleanup/hide/removeWidget，只等销毁；延后一帧不影响
        视觉（它们已不在布局里），但把 setParent 的原生 HWND 操作挪出了切换帧。
        sendPostedEvents 仍在这里调用：renderer 退出依赖它，切完一帧内完成
        与旧行为在时间上只差一帧。
        """
        if not items:
            return

        def _run() -> None:
            from PyQt5.QtCore import QCoreApplication

            for w in items:
                try:
                    if sip.isdeleted(w):
                        continue
                    w.setParent(None)
                    w.deleteLater()
                except RuntimeError, AttributeError:
                    continue
            try:
                QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
            except Exception:  # noqa: BLE001
                pass

        QTimer.singleShot(0, _run)

    def _clear_chat_area(self, delete_widgets: bool = True, *, keep_home: bool = False):
        # [首屏一次显示] 聊天区整体清空 = 当前等待已无意义（会话删除/清空/切换），
        # 立刻撤罩，避免残留一轮等待在空聊天区上超时后才揭开。
        self._history_drag_full = False
        self._cancel_history_first_paint()
        self._reply_token = object()
        self._current_assistant_card = None
        self._deferred_send_pending = 0
        self._pending_fresh_draft_card = None
        self._displayed_session_id = None
        # [A3-2] 工具卡映射清理：键=tool_call_id 无界增长、值持 MessageCard
        # 引用（卡销毁后成 sip 死 wrapper 常驻）。切会话后 tool_call_id 全新，
        # 旧映射全失效，直接 clear（两个读取点均有 None 兜底，安全）。
        self._tool_card_map.clear()
        # [T23 改动3] 清空聊天区 = 全部卡片离场，布局纪元递增
        # [T23 改动2] 同步重置可视集：卡片已全部销毁，id() 是内存地址，
        # 新卡可能复用旧地址 → 残留集合会让新卡被误判为「已在视口」跳过同步。
        self._last_visible_card_ids = set()
        self.__dict__.pop("_history_prefetch_top", None)
        self._visible_batch_start = 0
        self._visible_batch_end = 0
        self._is_loading_history_batches = False
        _clear_lazy_queue(self)
        self._prepared_history = None
        # 🐛 清空聊天区 = 会话上下文已切换，必须复位底部跟随。
        # 否则上一个会话遗留的 away=True 会让新会话首屏停在历史中间。
        self._reset_bottom_follow()
        # ★ B4：清空聊天区 = 当前卡片离场；已渲染页计数只保留驻留会话树占用的页
        kept_pages = 0
        kept_rendered = getattr(self, "_kept_rendered_pages", None)
        if callable(kept_rendered):
            try:
                kept_pages = kept_rendered()
            except Exception:  # noqa: BLE001 - 统计失败按 0 处理
                kept_pages = 0
        self._sync_global_rendered_pages(kept_pages)
        self._pending_kept_restore = None
        if keep_home:
            return
        # 先收集所有 widget（不能在迭代中修改 layout），再统一处理
        widgets = []
        while self.chat_layout.count():
            item = self.chat_layout.takeAt(0)
            if item and item.widget():
                widgets.append(item.widget())
        # 🛡️ 剔除已标记待删的 widget：_invalidate_welcome_card 对它做过
        # hide() + setParent(None) + deleteLater()，deleteLater 只排队不立即
        # 执行，此时其 C++ 对象仍活着但已脱离父窗口树。若继续走下方 hide()
        # （delete_widgets=False 分支）或 _detach_focus_from_widgets，会对一个
        # 半死的 QWebEngineView 操作原生 HWND → access violation 闪退。
        # 实测 2026-10-15 13:41 / 13:42 连崩两次，路径为插件热重载
        # → _invalidate_welcome_card → _schedule_initial_welcome →
        # _show_initial_welcome → 本函数。
        # _welcome_card_cache 已 pop 掉该项（invalidate 内），故此处不会再被复用。
        had_widgets = bool(widgets)
        alive_widgets = [w for w in widgets if not getattr(w, "_pending_delete", False)]
        for w in widgets:
            if getattr(w, "_pending_delete", False):
                # 从缓存/布局双重摘除，杜绝后续任何路径再触达
                try:
                    self.chat_layout.removeWidget(w)
                except Exception:
                    pass
        widgets = alive_widgets
        # 🐛 焦点摘除先于任何 hide()：焦点在待删子树内时，hide() 会触发 Qt
        # 焦点链自动转移 + 滚动区 scrollContentsBy 自动滚动（视口瞬跳，见
        # ui_helpers._detach_focus_from_widgets 注释）
        _detach_focus_from_widgets(widgets)
        # [T-018] 销毁链延后：setParent(None) 在 QWebEngineView 上是 1.11ms/卡
        # （plan 实测 12 卡 24.4ms），是清空段真正主头。cleanup 必须留在切换帧
        # （内含 detach_viewer 池化归还，延后会让新卡 miss 池 → 新建 Chromium
        # 100-500ms）；只有 setParent + deleteLater 推迟到下一帧。
        deferred_destroy: list = []
        for widget in widgets:
            # 唯一对话视图的欢迎页属于窗口，不属于任何会话的消息缓存。
            # 会话切换只停车；项目上下文或插件变化在再展示时就地更新同一个对象。
            if getattr(widget, "_is_welcome", False) and self._welcome_card_cache.get(self._window_id) is widget:
                widget.hide()
                continue
            if delete_widgets:
                # cleanup 释放 WebEngine renderer（viewer.cleanup → setHtml("")）；
                # removeWidget + 解除父引用后 deleteLater 才能让 renderer 自然退出
                # 🛡️ 必须先 hide() 再 setParent(None)：可见卡片（含 QWebEngineView
                # 原生 HWND）直接脱离父窗口树会变独立顶层窗口 → 白窗一闪（切换项目
                # /新建标签页清理旧卡片时 Chromium 弹出原生窗口）。
                if hasattr(widget, "cleanup"):
                    try:
                        widget.cleanup()
                    except Exception:
                        pass
                widget.hide()
                self.chat_layout.removeWidget(widget)
                if self._defer_destroy_enabled():
                    # 已 hide + 摘布局，视觉上已不可见；脱树/销毁推迟一帧
                    deferred_destroy.append(widget)
                else:
                    try:
                        widget.setParent(None)
                    except Exception:
                        pass
                    widget.deleteLater()
            else:
                widget.hide()
        if deferred_destroy:
            self._finish_destroy_after_reveal(deferred_destroy)
        # 新标签页的空布局只需复位窗口状态，无须清理其他标签页的缓存和堆。
        if not delete_widgets or not had_widgets:
            return
        clear_global_render_cache()
        QTimer.singleShot(0, self._flush_deleted_chat_widgets)

    @staticmethod
    def _flush_deleted_chat_widgets():
        """在下一拍消费 deleteLater，销毁已摘除的卡片并释放它们的视图。"""
        from PyQt5.QtCore import QCoreApplication

        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    # ── [A3-C] 方案 C：非活动标签卡片延迟销毁（DRIFOX_TAB_KEEP_SECS，默认 0） ──

    def _load_tab_keep_secs(self) -> int:
        """读取保留秒数：非法/缺失/负值回退 0（= 现状销毁链，逐字节等价）"""
        try:
            v = int(os.environ.get("DRIFOX_TAB_KEEP_SECS", ""))
            if v > 0:
                return v
        except ValueError:
            pass
        return 0

    def _session_is_running(self, session_id: str) -> bool:
        """运行中判据：与 backend 会话 pin 同源（runner.busy / 服务快照 running·queued）。"""
        sid = str(session_id or "")
        if not sid:
            return False
        backend = self.__dict__.get("backend")
        if backend is None:
            return False
        try:
            predicate = getattr(backend, "is_session_pinned", None)
            if callable(predicate):
                return bool(predicate(sid))
        except Exception:  # noqa: BLE001 - 判据失败继续回退
            pass
        try:
            snapshot = backend.session_snapshot(sid) if hasattr(backend, "session_snapshot") else None
            if isinstance(snapshot, dict) and (snapshot.get("running") or snapshot.get("queued")):
                return True
        except Exception:  # noqa: BLE001 - 快照失败按未运行
            pass
        try:
            runner = backend.session_runner(sid) if hasattr(backend, "session_runner") else None
            if runner is not None and bool(getattr(runner, "busy", False)):
                return True
        except Exception:  # noqa: BLE001 - runner 查询失败按未运行
            pass
        return False

    def _find_loaded_session_by_id(self, session_id: str):
        sm = self.__dict__.get("session_manager")
        if sm is None or not session_id:
            return None
        try:
            for session in sm.get_all_sessions():
                if getattr(session, "session_id", "") == session_id:
                    return session
        except Exception:  # noqa: BLE001 - 查询失败按无会话
            pass
        return None

    def _capture_kept_stream_snapshot(self, session_id: str):
        """切走运行中会话时记下 worker 当前轮的完整消息，供切回时差量补水。"""
        try:
            backend = self.__dict__.get("backend")
            if backend is None:
                return None
            worker = backend.worker_state(session_id)
            return worker["messages"] if worker else None
        except Exception:  # noqa: BLE001 - 快照失败退回整卡重建
            return None

    def _kept_rendered_pages(self) -> int:
        total = 0
        for entry in (self.__dict__.get("_kept_session_tabs") or {}).values():
            for widget in entry.get("widgets") or ():
                try:
                    if self._is_widget_alive(widget):
                        total += _rendered_web_pages(widget)
                except Exception:  # noqa: BLE001
                    continue
        return total

    def _remember_session_card_cache_meta(self, session_id: str, has_widgets: bool, *, known_ids=None) -> None:
        cache = self.__dict__.get("_session_card_cache")
        if cache is None or not session_id:
            return
        cache[session_id] = {
            "batch_count": len(self._message_batch),
            "visible_batch_start": self._visible_batch_start,
            "visible_batch_end": self._visible_batch_end,
            "has_widgets": has_widgets,
            "cached_at": time.time(),
        }
        try:
            self._cleanup_session_card_cache(known_ids=known_ids) if known_ids is not None else self._cleanup_session_card_cache()
        except Exception:  # noqa: BLE001
            pass

    def _reset_search_on_session_leave(self):
        bar = self.__dict__.get("_message_search_bar")
        if self.__dict__.get("_message_search_query") or (bar is not None and not bar.isHidden()):
            self._close_message_search()

    def _park_or_cache_current_session_cards(self, *, previous_session=None, running_hint=None, known_ids=None) -> bool:
        """离开当前会话前调用：可驻留（运行中 / 保留期）则保留卡片树，否则走原销毁链。"""
        # 新建、分支和切换都在驻留前清除高亮，避免旧查询跟随缓存卡片回来。
        self._reset_search_on_session_leave()
        try:
            if (self._keep_previous_session_tab() if running_hint is None and known_ids is None else
                    self._keep_previous_session_tab(running_hint=running_hint, known_ids=known_ids)):
                return True
        except Exception:  # noqa: BLE001 - 驻留失败退回原销毁链
            logger.exception("[KeptSession] 驻留当前会话卡片失败，退回销毁链")
        if previous_session is not None or known_ids is not None:
            self._cache_current_session_cards(previous_session=previous_session, known_ids=known_ids)
        else:
            self._cache_current_session_cards()
        return False

    def _hook_kept_activity(self) -> None:
        """挂活动表变化：后台运行结束后让驻留的运行中会话退役。"""
        if self.__dict__.get("_kept_activity_hooked", False):
            return
        try:
            tm = TabManagerWindow.get_instance()
        except Exception:  # noqa: BLE001
            tm = None
        if tm is None:
            return
        try:
            tm.activity_changed.connect(self._on_kept_activity_changed)
            self._kept_activity_hooked = True
        except Exception:  # noqa: BLE001
            pass

    def _on_kept_activity_changed(self, session_id: str, _row) -> None:
        sid = str(session_id or "")
        entry = (self.__dict__.get("_kept_session_tabs") or {}).get(sid)
        if entry is None or not entry.get("running"):
            return
        entry["activity_revision"] = entry.get("activity_revision", 0) + 1
        # 推迟一拍：行移除后宿主还会尝试排队续发（新 run 可能立刻开始）。
        try:
            QTimer.singleShot(
                0,
                lambda held=sid: self._safe_timer_call(lambda: self._retire_kept_running_if_idle(held)),
            )
        except Exception:  # noqa: BLE001
            pass

    def _retire_kept_running_if_idle(self, session_id: str, *, pinned_hint=None) -> None:
        entry = (self.__dict__.get("_kept_session_tabs") or {}).get(session_id)
        if entry is None or not entry.get("running"):
            return
        if pinned_hint is None:
            backend = self.__dict__.get("backend")
            query = getattr(backend, "query_history_pinned", None)
            if callable(query):
                if entry.get("retire_pending"):
                    return
                entry["retire_pending"] = True
                revision = entry.get("activity_revision", 0)
                from weakref import ref

                owner = ref(self)

                def settled(pinned, error):
                    host = owner()
                    if host is None or host.__dict__.get("_is_destroyed"):
                        return
                    if (host.__dict__.get("_kept_session_tabs") or {}).get(session_id) is not entry:
                        return
                    entry.pop("retire_pending", None)
                    if entry.get("activity_revision", 0) != revision:
                        host._retire_kept_running_if_idle(session_id)
                    elif error is None and pinned is False:
                        host._retire_kept_running_if_idle(session_id, pinned_hint=False)

                try:
                    query(session_id, settled)
                except Exception:  # noqa: BLE001
                    entry.pop("retire_pending", None)
                return
            if self._session_is_running(session_id):
                return
        elif pinned_hint:
            return
        keep = self._load_tab_keep_secs()
        if keep <= 0:
            # 运行中捕获的卡片树缺后台收尾内容（终态只落库不补 UI）：默认不留，
            # 切回时按历史最新记录重建。
            self._expire_kept_session(session_id)
            return
        # 转普通 LRU：沿用非运行会话的单槽语义，挤掉旧的未运行驻留
        for held_sid in [
            other
            for other, held in list(self._kept_session_tabs.items())
            if other != session_id and not held.get("running")
        ]:
            self._expire_kept_session(held_sid)
        entry["running"] = False
        entry["stream_snapshot"] = None
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(lambda held=session_id: self._expire_kept_session(held))
        timer.start(keep * 1000)
        entry["timer"] = timer

    def _keep_previous_session_tab(self, *, running_hint=None, stream_snapshot=None, known_ids=None) -> bool:
        """切走时保留当前会话的卡片 widget（多槽）。

        - 运行中会话（_session_is_running）：常驻，不设过期，可同时驻留多个。
        - 非运行会话：沿用 DRIFOX_TAB_KEEP_SECS（默认 0），只保留最近一个。
        """
        keep = self._load_tab_keep_secs()
        if not self._displayed_session_id or not self.chat_layout.count():
            return False
        sid = self._displayed_session_id  # _take_chat_widgets 会置空它，先取
        running = self._session_is_running(sid) if running_hint is None else running_hint
        if not running and keep <= 0:
            return False
        self._hook_kept_activity()
        if sid in self._kept_session_tabs:
            self._expire_kept_session(sid)
        if not running:
            # 非运行会话沿用原单槽语义：挤掉旧的未运行驻留
            for held_sid in [
                other for other, entry in list(self._kept_session_tabs.items()) if not entry.get("running")
            ]:
                self._expire_kept_session(held_sid)
        try:
            self._save_session_reading_position()
        except Exception:  # noqa: BLE001 - 阅读位置保存失败不拦驻留
            pass
        active_card = self.__dict__.get("_current_assistant_card")
        widgets = self._take_chat_widgets()  # hide + 摘布局 + 跳过欢迎卡（现成助手）
        if not widgets:
            return False
        snap = (
            self._batch_cards,
            self._message_batch,
            getattr(self, "_user_prefix_cache", [0]),
            self._node_batch_map_cache,
        )
        timer = None
        if not running:
            # 不挂 parent：__new__ 最小实例（测试）无 QObject 包装；生产中槽引用
            # 保持 timer 存活，到期/切回后槽移除即无泄漏
            timer = QTimer()
            timer.setSingleShot(True)
            timer.timeout.connect(lambda held=sid: self._expire_kept_session(held))
            timer.start(keep * 1000)
        self._kept_session_tabs[sid] = {
            "sid": sid,
            "widgets": widgets,
            "snap": snap,
            "timer": timer,
            "question_batch_index": self.__dict__.get("_question_batch_index"),
            "placeholders": dict(self.__dict__.get("_batch_placeholders", {}) or {}),
            "overheads": dict(self.__dict__.get("_batch_placeholder_overhead", {}) or {}),
            "full_range": self.__dict__.get("_history_drag_full", False),
            "window": (self._visible_batch_start, self._visible_batch_end),
            "running": running,
            "stream_snapshot": (self._capture_kept_stream_snapshot(sid) if running_hint is None else stream_snapshot) if running else None,
            "active_card": active_card,
            "pending_lazy_cards": tuple(self._pending_lazy_cards),
        }
        # 占位登记随驻留树归档：当前会话上下文已不复用这些占位控件
        self._batch_placeholders = {}
        self._batch_placeholder_overhead = {}
        if known_ids is None:
            self._remember_session_card_cache_meta(sid, has_widgets=True)
        else:
            self._remember_session_card_cache_meta(sid, has_widgets=True, known_ids=known_ids)
        # 状态重置段：与 _clear_chat_area 头部语义保持同步（widget 已由
        # _take_chat_widgets 摘出，这里只复位窗口状态，供新会话干净重建）
        self._visible_batch_start = 0
        self._visible_batch_end = 0
        self._is_loading_history_batches = False
        _clear_lazy_queue(self)
        self._prepared_history = None
        self._history_drag_full = False
        self._reset_bottom_follow()
        # 已渲染页计数只保留驻留树占用的页（当前会话卡已转入驻留）
        self._sync_global_rendered_pages(self._kept_rendered_pages())
        return True

    def _restore_kept_session(self, session_id: str) -> bool:
        """切回驻留中的会话：零重建恢复（widget 回布局 + 快照还原）"""
        kept = self._kept_session_tabs.pop(session_id, None)
        if kept is None:
            return False
        timer = kept.get("timer")
        if timer is not None:
            try:
                timer.stop()
            except RuntimeError:
                pass
        widgets = [w for w in kept["widgets"] if self._is_widget_alive(w)]
        if not widgets:
            self._sync_global_rendered_pages(
                max(0, int(getattr(self, "_rendered_card_count", 0)) - self._kept_pages_of_entry(kept))
            )
            return False
        # 驻留期间运行态变了（后台结束 / 久置后重新开跑）：内容已失真，退役重载
        if bool(kept.get("running")) != self._session_is_running(session_id):
            self._expire_kept_entry(kept)
            return False
        # 保留的是有内容的会话：先摘掉可能挂在布局里的欢迎卡（它属于空会话
        # 展示），否则前置插入后欢迎卡会被压到消息下方。
        if any(
            getattr(
                self.chat_layout.itemAt(i).widget() if self.chat_layout.itemAt(i) else None,
                "_is_welcome",
                False,
            )
            for i in range(self.chat_layout.count())
        ):
            self._hide_welcome_cards()
        for i, w in enumerate(widgets):
            # 前置恢复：保留的是切走时的完整历史，它恒早于切走期间新产生的
            # 布局项（如插话消费新开的回复卡）。直接 addWidget 会把历史追加到
            # 这些新卡之后，消息顺序错乱（流式卡跑到对应问题卡之上）。
            add_message_to_layout(w, self.chat_layout, insert_index=i)
        _batch_cards, _message_batch, prefix, node_cache = kept["snap"]
        self._batch_cards = _batch_cards
        self._message_batch = _message_batch
        self._user_prefix_cache = prefix
        self._question_batch_index = kept.get("question_batch_index")
        self._node_batch_map_cache = node_cache
        self._batch_placeholders = kept["placeholders"]
        self._batch_placeholder_overhead = kept["overheads"]
        self._history_drag_full = kept["full_range"]
        self._visible_batch_start, self._visible_batch_end = kept["window"]
        self._displayed_session_id = session_id
        # 驻留期间后台可能有新消息落库：只重建发生变化的尾段批次，前缀卡片原样保留
        if self._reconcile_restored_kept_batches(session_id, kept):
            kept["stream_snapshot"] = None
        # 切走会清空窗口的懒渲染队列。尾段校准后，只续排仍在当前布局中的旧卡。
        if pending := kept.pop("pending_lazy_cards", ()):
            self._pending_lazy_cards.extend(
                card
                for card in pending
                if self._is_widget_alive(card) and not card._lazy_rendered and self.chat_layout.indexOf(card) >= 0
            )
            self._resume_pending_lazy_cards()
        self._pending_kept_restore = kept if kept.get("running") else None
        return True

    def _reconcile_restored_kept_batches(self, session_id: str, kept: Optional[dict] = None) -> bool:
        """驻留期间后台有新消息落库：只重建变化尾段批次，前缀卡片保持原样。

        返回 True 表示重建过尾段卡片（调用方须清掉流式差量基线）。
        """
        sm = self.__dict__.get("session_manager")
        session = sm.get_current_session() if sm is not None else None
        if session is None or getattr(session, "session_id", "") != session_id:
            return False
        try:
            fresh = engine_messages.group_messages_for_display(
                getattr(session, "messages", None) or [],
                compaction_cache=getattr(session, "compaction_cache", None),
            )
        except Exception:  # noqa: BLE001 - 分组失败保持驻留原样
            return False
        old = self.__dict__.get("_message_batch") or []
        prefix = 0
        limit = min(len(old), len(fresh))
        while prefix < limit and old[prefix] == fresh[prefix]:
            prefix += 1
        if prefix == len(old) and prefix == len(fresh):
            return False
        if bool(kept and kept.get("running")):

            def _is_reply_batch(batch) -> bool:
                return (
                    isinstance(batch, list)
                    and bool(batch)
                    and isinstance(batch[0], dict)
                    and str(batch[0].get("role") or "") in ("assistant", "tool")
                )

            # 运行中回合继续产出：差异只在最后一个助手批次内容上，或仅在尾部多出
            # 这一个助手批次 → 保留驻留的流式卡原地更新（不销毁 ServoView、不重建
            # 卡片），内容由 _resume_session_stream_ui 的补水接上。
            if prefix == len(old) == len(fresh) - 1 and _is_reply_batch(fresh[-1]):
                active_card = kept.get("active_card")
                if (
                    active_card is not None
                    and self._is_widget_alive(active_card)
                    and str(getattr(active_card, "role", "") or "") == "assistant"
                ):
                    self._message_batch = fresh
                    self._build_user_prefix_cache()
                    self._batch_cards = list(self._batch_cards[: len(old)]) + [[active_card]]
                    self._node_batch_map_cache = None
                    try:
                        active_card._message_index = len(fresh) - 1
                    except Exception:  # noqa: BLE001
                        pass
                    return False
            if (
                prefix == len(old) - 1 == len(fresh) - 1
                and _is_reply_batch(fresh[-1])
                and (not old[-1] or _is_reply_batch(old[-1]))
            ):
                self._message_batch = fresh
                self._build_user_prefix_cache()
                self._node_batch_map_cache = None
                return False
            # 发送后立刻切走：_fix_new_card_message_index 为新卡追加了尾部空占位槽
            # （[]），切回时后台还没产出 partial（或 user 消息尚未进 session.messages），
            # fresh 比 old 短或尾部仍是空槽。占位槽里的助手卡就是当前流式卡，不能当
            # 旧尾段销毁（否则 _current_assistant_card 悬垂，后续正文/工具回调全丢）。
            tail_old = old[prefix:]
            if tail_old and all(not batch for batch in tail_old):
                active_card = kept.get("active_card")
                if (
                    active_card is not None
                    and self._is_widget_alive(active_card)
                    and str(getattr(active_card, "role", "") or "") == "assistant"
                ):
                    fresh_tail = fresh[prefix:]
                    if len(fresh_tail) <= len(tail_old):
                        self._message_batch = list(fresh) + [[] for _ in range(len(tail_old) - len(fresh_tail))]
                        self._build_user_prefix_cache()
                        self._node_batch_map_cache = None
                        return False
        # 需要保留的前缀卡片/占位（其余布局项一律视为与当前消息不一致的旧尾段）
        preserved = set()
        for cards in self._batch_cards[:prefix]:
            for card in cards or ():
                preserved.add(id(card))
        for idx, holder in list((self._batch_placeholders or {}).items()):
            if idx < prefix:
                preserved.add(id(holder))
        doomed = []
        # 旧尾段批次卡与占位：摘除并销毁
        for idx in range(prefix, len(old)):
            cards = self._batch_cards[idx] if idx < len(self._batch_cards) else None
            for card in cards or ():
                if self._is_widget_alive(card):
                    doomed.append(card)
            if idx < len(self._batch_cards):
                self._batch_cards[idx] = None
            ph = self._batch_placeholders.pop(idx, None)
            self._batch_placeholder_overhead.pop(idx, None)
            if ph is not None:
                doomed.append(ph)
        self._message_batch = fresh
        self._build_user_prefix_cache()
        self._batch_cards = list(self._batch_cards[:prefix]) + [None] * (len(fresh) - prefix)
        self._node_batch_map_cache = None
        # 驻留期间留下的实时流式卡等未登记布局项也属于旧尾段：不清理会在重建尾段
        # 后与新卡并排出现两张助手卡（同轮内容撕裂/重复）。
        for i in range(self.chat_layout.count()):
            item = self.chat_layout.itemAt(i)
            widget = item.widget() if item is not None else None
            if widget is None or getattr(widget, "_is_welcome", False):
                continue
            if id(widget) in preserved:
                continue
            doomed.append(widget)
        unique_doomed = []
        seen_ids = set()
        for widget in doomed:
            if id(widget) in seen_ids:
                continue
            seen_ids.add(id(widget))
            if self._is_widget_alive(widget):
                unique_doomed.append(widget)
        if unique_doomed:
            delete_widgets_from_layout(unique_doomed, self.chat_layout, call_cleanup=True)
            self._last_visible_card_ids -= {id(w) for w in unique_doomed}
        if len(fresh) != len(old):
            # 尾段长度变化（后台新增消息）：已加载窗口推进到新末尾
            self._visible_batch_end = len(fresh)
            self._visible_batch_start = max(
                0,
                self._visible_batch_end - int(getattr(self, "_initial_visible_batch_count", 12)),
            )
        elif self._visible_batch_end > len(fresh):
            self._visible_batch_end = len(fresh)
            self._visible_batch_start = min(
                self._visible_batch_start,
                max(0, self._visible_batch_end - int(getattr(self, "_initial_visible_batch_count", 12))),
            )
        if prefix < len(fresh):
            self._render_message_to_card(fresh[prefix:], batch_offset=prefix)
        try:
            self._refresh_all_cards_round_index()
        except Exception:  # noqa: BLE001
            pass
        return True

    @staticmethod
    def _kept_pages_of_entry(kept: dict) -> int:
        total = 0
        for widget in kept.get("widgets") or ():
            try:
                total += _rendered_web_pages(widget)
            except Exception:  # noqa: BLE001
                continue
        return total

    def _expire_kept_entry(self, kept: Optional[dict]) -> None:
        """对单个驻留项执行原销毁链（cleanup→hide→脱父→deleteLater）。"""
        if kept is None:
            return
        timer = kept.get("timer")
        if timer is not None:
            try:
                timer.stop()
            except RuntimeError:
                pass
        released = 0
        expired_widgets = []
        for widget in kept.get("widgets") or ():
            if not self._is_widget_alive(widget):
                continue
            try:
                released += _rendered_web_pages(widget)
            except Exception:  # noqa: BLE001
                pass
            expired_widgets.append(widget)
            if hasattr(widget, "cleanup"):
                try:
                    widget.cleanup()
                except Exception:
                    pass
            try:
                widget.hide()
                if widget.parent() is not None:
                    widget.setParent(None)
            except Exception:
                pass
            widget.deleteLater()
        if expired_widgets:
            # 只剔除指向已销毁驻留卡的映射，不误伤当前会话的工具卡映射
            tool_map = self.__dict__.get("_tool_card_map")
            if isinstance(tool_map, dict) and tool_map:
                dead_ids = {id(w) for w in expired_widgets}
                for key, card in list(tool_map.items()):
                    if id(card) in dead_ids:
                        tool_map.pop(key, None)
        if released:
            self._sync_global_rendered_pages(max(0, int(getattr(self, "_rendered_card_count", 0)) - released))

    def _expire_kept_session(self, session_id: Optional[str] = None):
        """保留到期 / 名额腾挪 / 退役：对驻留卡片执行原销毁链。

        session_id=None 时释放全部驻留项（兼容整窗回收路径）。
        """
        kept_tabs = self.__dict__.get("_kept_session_tabs") or {}
        if session_id is None:
            entries = list(kept_tabs.values())
            kept_tabs.clear()
        else:
            entry = kept_tabs.pop(str(session_id), None)
            entries = [entry] if entry is not None else []
        pending = self.__dict__.get("_pending_kept_restore")
        if pending is not None and any(pending is entry for entry in entries):
            self._pending_kept_restore = None
        for entry in entries:
            self._expire_kept_entry(entry)

    def _take_chat_widgets(self) -> List[QWidget]:
        """从布局中取出所有 widgets，返回列表（不删除，由调用方负责删除）"""
        widgets: List[QWidget] = []
        self._reply_token = object()
        self._current_assistant_card = None
        self._deferred_send_pending = 0
        self._displayed_session_id = None
        while self.chat_layout.count():
            item = self.chat_layout.takeAt(0)
            if item and item.widget():
                w = item.widget()
                # 🐛 焦点摘除先于 hide()：焦点在待删子树内时 hide() 会触发 Qt
                # 焦点链自动转移 + 滚动区 scrollContentsBy 自动滚动（视口瞬跳，
                # 见 ui_helpers._detach_focus_from_widgets 注释）。列表在循环内
                # 逐个取出，故每次 hide 前调用；首次命中后焦点已清，后续零成本。
                _detach_focus_from_widgets([w])
                # 跳过欢迎卡片：它由 _welcome_card_cache 独立管理，
                # 不应被 _cache_current_session_cards 的 deleteLater 误删。
                if getattr(w, "_is_welcome", False):
                    w.hide()
                    continue
                w.hide()
                widgets.append(w)
        # [T36 P1] 会话切换后新卡可能复用刚释放卡片的堆地址（id() 相同）→
        # _sync_visible_cards_on_scroll 会误判「已在视口、宽度已同步」而永久
        # 跳过宽度同步；同时旧卡的 id 残留在集合里也会让后续高亮/同步错位。
        # 此处作废布局纪元 + 清空可视集，让新会话的卡片重新跑一轮判定。
        self._last_visible_card_ids = set()
        self.__dict__.pop("_history_prefetch_top", None)
        return widgets

    def _cache_current_session_cards(self, *, previous_session=None, known_ids=None):
        """
        切换会话时彻底清理当前会话的卡片，释放内存。

        性能优化：移除 QApplication.processEvents()（实测在切换项目中阻塞 UI 事件循环 ~100ms+）；
        deleteLater() 本身是延迟删除的，由 Qt 下一轮事件循环自然消费即可。
        全局渲染缓存清理 / 进程堆压缩也推到 singleShot(0) 下一帧，避免同步阻塞主线程。
        """
        # 从布局中取出所有 widgets
        self._save_session_reading_position()
        self._history_drag_full = False
        widgets = self._take_chat_widgets()
        _clear_lazy_queue(self)
        self._prepared_history = None

        current_session = previous_session if previous_session is not None else self.session_manager.get_current_session()
        if current_session:
            self._session_card_cache[current_session.session_id] = {
                "batch_count": len(self._message_batch),
                "visible_batch_start": self._visible_batch_start,
                "visible_batch_end": self._visible_batch_end,
                "has_widgets": bool(widgets),
                "cached_at": time.time(),
            }

        # 缓存淘汰：写入后立即按 MAX_SESSION_CARD_CACHE_SIZE 淘汰过期条目，
        # 防止 _session_card_cache 随会话切换无限增长（复活 _cleanup_session_card_cache）。
        try:
            self._cleanup_session_card_cache(known_ids=known_ids) if known_ids is not None else self._cleanup_session_card_cache()
        except Exception:
            pass

        from ..history_span import HistorySpan

        # 彻底删除所有卡片及其子资源
        for widget in widgets:
            if type(widget) is HistorySpan:
                # 已由 _take_chat_widgets 摘下并隐藏，和滚动回收走相同的删除路径。
                widget.deleteLater()
                continue
            if isinstance(widget, MessageCard) and self._is_widget_alive(widget):
                widget.cleanup()
                if type(widget) is MessageCard:
                    # _take_chat_widgets 已隐藏并摘布局，cleanup 已归还或关闭视图。
                    # 让 Qt 在原父对象下销毁，避免把整棵控件树临时改成顶层窗口。
                    widget.deleteLater()
                    continue
            # 其他控件可能持有自己的原生视图，保留先隐藏再脱离的顺序。
            try:
                widget.hide()
                if widget.parent() is not None:
                    widget.setParent(None)
            except Exception:
                pass
            widget.deleteLater()

        if not widgets:
            return
        base_tokens.clear_session_token_caches(keep_text_estimates=True)
        QTimer.singleShot(0, self._flush_deleted_chat_widgets)

    def _cleanup_session_card_cache(self, *, known_ids=None):

        all_session_ids = set(session_ids(self.session_manager)) if known_ids is None else set(known_ids)
        cleanup_stale_card_cache(self._session_card_cache, all_session_ids, constants.MAX_SESSION_CARD_CACHE_SIZE)

    def _is_widget_alive(self, widget: Optional[QWidget]) -> bool:
        """检查 widget 是否存活（保留向后兼容）"""
        return is_widget_alive(widget)

    def _restore_cached_session_cards(self, session: ChatSession) -> bool:
        """缓存仅存元信息，恒走全量重建（本方法恒返回 False）。"""
        if not session.messages:
            return False

        cache_entry = self._session_card_cache.get(session.session_id)
        if not cache_entry:
            return False
        if not isinstance(cache_entry, dict):
            self._session_card_cache.pop(session.session_id, None)
            return False
        cached_cards = cache_entry.pop("cards", None)
        if cached_cards:
            for card in cached_cards:
                if hasattr(card, "cleanup"):
                    try:
                        card.cleanup()
                    except Exception:
                        pass
                if hasattr(card, "deleteLater"):
                    try:
                        card.deleteLater()
                    except Exception:
                        pass
            self._session_card_cache.pop(session.session_id, None)
            return False
        # 元信息无法恢复 UI；消费掉记录，随后用当前会话消息分组一次。
        self._session_card_cache.pop(session.session_id, None)
        return False

    def _refresh_welcome_card_data(self) -> bool:
        """历史变化无需重绘欢迎页。仅在卡片尚未创建或已销毁时补建。"""
        cached = self._welcome_card_cache.get(self._window_id)
        return cached is not None and MessageBatchMixin._qt_widget_alive(cached)

    def _get_or_create_welcome_card(self) -> MessageCard:
        # 插件页面保留窗口级项目上下文。
        cached = self._welcome_card_cache.get(self._window_id)
        if cached is not None:
            # 🛡️ 同上：父链存活探测，避免把悬垂 widget 重新插回布局
            if MessageBatchMixin._qt_widget_alive(cached):
                if isinstance(cached, MessageCard):
                    if self.isVisible():
                        if self._prepare_cached_welcome_card(cached):
                            return cached
                        self._invalidate_welcome_card()
                    else:
                        cached._welcome_context_dirty = True
                        return cached
                else:
                    return cached
            else:
                self._welcome_card_cache.pop(self._window_id, None)

        # 欢迎卡工厂不消费智能体名称或描述，不为它查询会话后端。
        mode = self._initial_welcome_mode()
        welcome_card = create_welcome_card(
            self,
            mode=mode,
            context_provider=self._build_ui_context,
        )
        # 启动时首选插件可能尚未注册，记住该目标；注册回执可以就地恢复，
        # 而非保留首次显示的临时首页。手动点选会在卡片上取消恢复意图。
        preferred = base_state.get("welcome_plugin_tab", "")
        if preferred and preferred != mode:
            welcome_card._welcome_deferred_mode = preferred
        welcome_card._is_welcome = True
        welcome_card.contextActionRequested.connect(self.handle_recommended_question)
        # PyQt 层模式切换 → 持久化到 app.config（不重建卡片，避免 QWebEngine 重建开销）
        welcome_card.welcomeModeChanged.connect(self._on_welcome_mode_changed)
        self._welcome_card_cache[self._window_id] = welcome_card
        # 🛡️ 悬垂指针防护：卡片 setParent(容器) 后 ownership 归 C++，父容器析构时
        # Qt 会递归删除它，而本缓存仍持有 Python 引用。sip.isdeleted() 对
        # 「ownership 在 C++ 侧」的对象**返回 False** —— 于是
        # _invalidate_welcome_card 会对其调 hide() → access violation 闪退
        # （实测：卸载 UI 插件后再重新启用）。挂 destroyed 信号，在 C++ 析构
        # 瞬间摘掉缓存项，失效路径拿到 None 即安全返回。
        #   弱引用 self：避免卡片反向持有窗口形成引用环，窗口无法回收。
        _wid = self._window_id
        _self_ref = weakref.ref(self)
        _card_ref = weakref.ref(welcome_card)

        def _drop_cached_card(_obj=None):
            mw = _self_ref()
            # 切项目时旧卡 deleteLater 可能晚于新卡挂载，不能摘掉新卡的搜索入口。
            if mw is not None and mw._welcome_card_cache.get(_wid) is _card_ref():
                mw._welcome_card_cache.pop(_wid, None)

        welcome_card.destroyed.connect(_drop_cached_card)
        return welcome_card

    def _on_welcome_mode_changed(self, new_mode: str):
        """欢迎卡片右上角 segmented tabs 切换回调：写 QSettings"""
        from ...dependencies import base_settings

        cfg = base_settings()
        if new_mode in ("sessions", "projects"):
            # 内置 mode：写 welcome_mode 并清空插件 tab 记忆（记忆存 app_state，不入配置）
            if base_state.get("welcome_plugin_tab"):
                base_state.set("welcome_plugin_tab", "")
            if cfg.welcome_mode.value == new_mode:
                return
            cfg.welcome_mode.value = new_mode
            cfg.save()
        else:
            # 插件注册的 welcome tab：welcome_mode 的 OptionsValidator.correct
            # 会把非法值纠正回 sessions，插件 tab 记忆存 app_state。重启后仅当该 tab
            # 仍注册时恢复（见 resolve_initial_welcome_mode），插件卸载/停用则
            # 回退内置 mode，不影响正常启动。
            if base_state.get("welcome_plugin_tab") == new_mode:
                return
            base_state.set("welcome_plugin_tab", new_mode)

    def _sanitize_user_message_for_display(self, content: str) -> str:
        """清理用户消息用于显示（保留向后兼容）"""
        return sanitize_user_message_for_display(content)

    def _get_user_round_index_for_batch_index(self, batch_index: int, batch_offset: int = 0) -> int:
        """
        计算给定 batch 索引对应的 round_index（user 轮次索引）

        逻辑：
        - 对于 user batch：round_index = 前面有多少个 user batch
        - 对于 assistant batch：round_index = 前面有多少个 user batch - 1

        优化：使用前缀和缓存实现 O(1) 复杂度（每次 _message_batch 更新时重建缓存）

        Args:
            batch_index: batch 在 _message_batch 中的索引
            batch_offset: 当前加载批次的起始偏移量（用于分批加载历史消息）

        Returns:
            round_index：从 0 开始的用户轮次索引
        """
        global_batch_index = batch_index

        # 边界检查
        if global_batch_index < 0 or global_batch_index >= len(self._message_batch):
            return 0

        # 🛡️ 缓存失同步自愈：_user_prefix_cache 派生自 _message_batch，长度必须是
        # len+1。历史上有增量点只扩 _message_batch 没重建缓存（2026-11-06 撤销按钮
        # IndexError），这里就地重建是确定性修复（数据源唯一），并告警定位漏点。
        if global_batch_index >= len(self._user_prefix_cache):
            logger.warning(
                "[RoundIndex] _user_prefix_cache 失同步，就地重建: "
                f"cache_len={len(self._user_prefix_cache)}, "
                f"batch_len={len(self._message_batch)}, idx={global_batch_index}"
            )
            self._build_user_prefix_cache()
            if global_batch_index >= len(self._user_prefix_cache):
                return 0

        # 使用前缀和缓存 O(1) 获取 user 数量
        user_count = self._user_prefix_cache[global_batch_index]

        # 对于 assistant/tool batch，round_index 需要减 1
        batch = self._message_batch[global_batch_index]
        if not batch:
            return user_count
        current_role = batch[0].get("role")
        if current_role != "user":
            user_count = max(0, user_count - 1)

        return user_count

    def _build_user_prefix_cache(self) -> None:
        """
        构建 user 数量的前缀和缓存数组

        _user_prefix_cache[i] = 前 i 个 batch 中有多少个 user
        prefix[0] = 0（表示"前 0 个 batch 中的 user 数量"）
        prefix 长度 = len(_message_batch) + 1
        """
        prepared = self.__dict__.get("_prepared_history")
        if prepared is not None and prepared.batches is not self._message_batch:
            self._prepared_history = None
        self._question_batch_index = QuestionBatchIndex(self._message_batch)
        self._user_prefix_cache = self._question_batch_index.prefix

    def _refresh_all_cards_round_index(self):
        """
        删除/撤销操作后，重新同步所有存活 user 卡片的 _round_index。

        ⚠️ 不能只遍历 chat_layout，因为懒加载/回收的卡片不在布局中。
        必须基于 _batch_cards 遍历，使用 _message_batch 计算正确的 round_index。

        注意：清理 _batch_cards 中对已删除卡片的引用，防止 RuntimeError。
        """
        cleaned_any = False
        for batch_idx, cards in enumerate(self._batch_cards):
            if not cards:
                continue
            # 防止 _batch_cards 比 _message_batch 长（删除操作后未同步）
            if batch_idx >= len(self._message_batch):
                continue

            # 过滤掉已删除的卡片（sip.isdeleted）
            alive_cards = [w for w in cards if not sip.isdeleted(w)]
            if len(alive_cards) != len(cards):
                self._batch_cards[batch_idx] = alive_cards if alive_cards else None
                cleaned_any = True
                if not alive_cards:
                    continue
                cards = alive_cards

            for widget in cards:
                if not isinstance(widget, MessageCard):
                    continue
                if getattr(widget, "_is_welcome", False):
                    continue
                if widget.role == "user":
                    widget._round_index = self._get_user_round_index_for_batch_index(batch_idx)

        if cleaned_any:
            logger.debug("[RefreshRound] Cleaned up deleted card references from _batch_cards")

    # ==================== Batch 结构同步 ====================

    def _clamp_visible_batch_window(self) -> None:
        """把可见批次窗口夹回 _batch_cards 界内（批量结构收缩后调用）。

        🐛 截断/删除 round/重新分组只同步 _message_batch 与 _batch_cards，
        _visible_batch_start/end 残留旧大值。回收器在几何不可用时退回该窗口
        （_resolve_viewport_range 的 fallback），推出越界 active_start →
        above 回收循环 IndexError（2026-10-20 真机：流式期间每 500ms 崩一次，
        几何可用的拍不崩故呈间歇性）。
        """
        n = len(self._batch_cards)
        if n == 0:
            self._visible_batch_start = 0
            self._visible_batch_end = 0
            return
        if self._visible_batch_start >= n:
            self._visible_batch_start = n - 1
        if self._visible_batch_end > n:
            self._visible_batch_end = n

    def _sync_batch_structures(self):
        """
        同步 _message_batch 与 session.messages 的当前状态。
        仅在发送新消息或流式完成后调用。
        不改变任何卡片上的 _message_index（渲染代码已正确设置），
        只保持 _message_batch / _batch_cards 长度与 session 一致。
        """
        session = self.session_manager.get_current_session()
        if not session:
            return

        new_batch = engine_messages.group_messages_for_display(
            session.messages, compaction_cache=getattr(session, "compaction_cache", None)
        )
        self._message_batch = new_batch
        self._build_user_prefix_cache()

        # 扩展/裁剪 _batch_cards 到新长度
        new_len = len(new_batch)
        if new_len > len(self._batch_cards):
            self._batch_cards.extend([None] * (new_len - len(self._batch_cards)))
        elif new_len < len(self._batch_cards):
            self._batch_cards = self._batch_cards[:new_len]
        # 🛡️ 结构收缩后窗口可能残留旧大值，夹回界内（见 helper 注释）
        self._clamp_visible_batch_window()

    def _register_new_cards_into_batches(self) -> None:
        """把 chat_layout 中尚未登记进 _batch_cards 的卡片补齐登记。

        🔧 内存修复（T5）：_sync_batch_structures() 只把 _batch_cards 扩展到新长度
        （填 None），新建的 MessageCard 不会自动登记；而回收函数
        _recycle_out_of_view_batches 只遍历 _batch_cards 且跳过 None 项，导致聊天
        新建的卡片永远进不了回收视野 —— 每张卡正文是一个 CodeWebViewer
        （QWebEngineView），长时间对话会无限累积，聊几十轮即达 1GB。

        幂等：已登记的批次只做去重追加，不重复、不覆盖、不重排、不动占位。
        """
        n = len(self._batch_cards)
        if n == 0:
            return
        try:
            for i in range(self.chat_layout.count()):
                item = self.chat_layout.itemAt(i)
                widget = item.widget() if item else None
                if not isinstance(widget, MessageCard):
                    continue
                if getattr(widget, "_is_welcome", False):
                    continue
                if not self._is_widget_alive(widget):
                    continue
                mi = getattr(widget, "_message_index", None)
                if mi is None or not (0 <= mi < n):
                    continue
                if self._batch_cards[mi] is None:
                    self._batch_cards[mi] = [widget]
                elif widget not in self._batch_cards[mi]:
                    self._batch_cards[mi].append(widget)
        except Exception as e:
            logger.debug(f"[Memory] 登记新卡片到批次失败: {e}")

    def _advance_visible_batch_window(self) -> None:
        """发新消息/流式完成后推进可见批次窗口（视口在底部语义）。

        🔧 内存修复（T5）：原代码只推进 _visible_batch_end 而不推进
        _visible_batch_start，于是 active_start 恒为 0、active_end 恒为
        「批次总数 + buffer」——回收范围为空，_recycle_out_of_view_batches
        永远不回收任何卡片。补推进 start 后，上方超出缓冲区的历史卡片才会被回收，
        底部新卡片仍在窗口内，不会被误删。
        """
        self._visible_batch_end = len(self._message_batch)
        if self.__dict__.get("_history_drag_full"):
            self._visible_batch_start = 0
            return
        self._visible_batch_start = max(0, self._visible_batch_end - self._initial_visible_batch_count)

    def _prepare_round_removal(self, card):
        """只展开删除区间后的第一张用户卡，让布局扫描在正确的位置停止。"""
        if not self.__dict__.get("_history_drag_full"):
            self._materialize_placeholder_batches_for_rebuild()
            return
        owners = {widget: idx for idx, widget in self._batch_placeholders.items()}
        for pos in range(self.chat_layout.indexOf(card) + 1, self.chat_layout.count()):
            widget = self.chat_layout.itemAt(pos).widget()
            if isinstance(widget, MessageCard) and widget.role == "user":
                return
            first = owners.get(widget)
            if first is None:
                continue
            count = widget.__dict__.get("_history_span", (1,))[0]
            for idx in range(first, first + count):
                batch = self._message_batch[idx]
                if batch and batch[0].get("role") == "user":
                    self._restore_batch_ui(idx)
                    return

    def _reindex_history_layout(self):
        """结构编辑后，按布局顺序为仍存活的卡片和整段占位重新编号。"""
        slots: list[list[MessageCard] | None] = [None] * len(self._message_batch)
        owners = {widget: idx for idx, widget in self._batch_placeholders.items()}
        placeholders = {}
        overheads = {}
        index = 0
        last_batch = None
        for pos in range(self.chat_layout.count()):
            widget = self.chat_layout.itemAt(pos).widget()
            first = owners.get(widget)
            if first is not None:
                placeholders[index] = widget
                if first in self._batch_placeholder_overhead:
                    overheads[index] = self._batch_placeholder_overhead[first]
                index += widget.__dict__.get("_history_span", (1,))[0]
                last_batch = None
            elif isinstance(widget, MessageCard) and not getattr(widget, "_is_welcome", False):
                old_idx = getattr(widget, "_message_index", None)
                if old_idx is not None and old_idx == last_batch:
                    slots[index - 1].append(widget)
                elif index < len(slots):
                    slots[index] = [widget]
                    index += 1
                else:
                    continue
                widget._message_index = index - 1
                last_batch = old_idx
        self._batch_cards = slots
        self._batch_placeholders = placeholders
        self._batch_placeholder_overhead = overheads
        self._clamp_visible_batch_window()

    def _rebuild_batch_cards_from_layout(self, removed_batches=None) -> None:
        """
        从 chat_layout 中存活卡片按顺序重建 _batch_cards。

        删除中间 round 后，_message_batch 已被 group_messages_for_display 截断为新长度，
        但 chat_layout 中后面 round 的卡片（如 c_u2）仍存活。

        不能用 _sync_batch_structures 的裁剪逻辑（_batch_cards[:new_len]），
        因为这会丢掉仍存活但 batch_idx 已偏移的后面 round 卡片，
        导致后续它们的 _round_index 永远无法被 _refresh_all_cards_round_index 更新。

        策略：
        1. 重置 _batch_cards 为 len(_message_batch) 个 None
        2. 遍历 chat_layout 中所有存活的非 welcome MessageCard（按 layout 顺序）
        3. 按顺序分配到 _batch_cards，同步更新每个 card 的 _message_index

        removed_batches：删除路径传入被删批次的旧下标。长会话只渲染尾部窗口
        （前面批次既无卡也无占位）时，按布局顺序从 0 编号会把存活卡片整体错位
        （_round_index 偏小 → 下次删除删错轮，2026-12-24）；提供该参数时改为
        「旧槽位摘除 + 其余槽位原样前移」，未渲染槽位的 None 保持不变。
        """
        if self.__dict__.get("_history_drag_full"):
            self._reindex_history_layout()
            return
        new_len = len(self._message_batch)
        if removed_batches:
            removed = {int(idx) for idx in removed_batches if isinstance(idx, int)}
            kept: List[Optional[List[MessageCard]]] = []
            for old_idx, slot in enumerate(self._batch_cards):
                if old_idx in removed:
                    continue
                kept.append(slot)
            if len(kept) == new_len:
                self._clear_batch_placeholders(remove_from_layout=True)
                for new_idx in range(len(kept)):
                    for card in kept[new_idx] or []:
                        if not sip.isdeleted(card):
                            card._message_index = new_idx
                self._batch_cards = kept
                self._clamp_visible_batch_window()
                logger.debug(
                    f"[Delete] _rebuild_batch_cards_from_layout: 精确移除 {len(removed)} 个批次槽位 → {new_len} slots"
                )
                return
        # 🛡️ 布局即将按存活卡片重建，占位必须一并摘掉：否则它们会留在
        # chat_layout 里占位，且与重建后的 _batch_cards 索引错位。
        self._clear_batch_placeholders(remove_from_layout=True)
        new_batch_cards: List[Optional[List[MessageCard]]] = [None] * new_len

        # 收集 layout 中所有存活的非 welcome MessageCard（按 layout 顺序）
        alive_cards: List[MessageCard] = []
        for i in range(self.chat_layout.count()):
            item = self.chat_layout.itemAt(i)
            if not item or not item.widget():
                continue
            widget = item.widget()
            if not isinstance(widget, MessageCard):
                continue
            if getattr(widget, "_is_welcome", False):
                continue
            if sip.isdeleted(widget):
                continue
            alive_cards.append(widget)

        # 按 layout 顺序分配到 _batch_cards
        for batch_idx, card in enumerate(alive_cards):
            if batch_idx >= new_len:
                # 防御：layout 卡片数不应超过 _message_batch 长度
                logger.warning(
                    f"[Delete] _rebuild_batch_cards_from_layout: alive cards "
                    f"({len(alive_cards)}) > _message_batch length ({new_len}), "
                    f"dropping card at layout position {batch_idx}"
                )
                break
            new_batch_cards[batch_idx] = [card]
            card._message_index = batch_idx

        self._batch_cards = new_batch_cards
        # 🛡️ 重建后批次数变化，窗口夹回界内（见 _clamp_visible_batch_window）
        self._clamp_visible_batch_window()
        # [T36 P2] 公共重建出口：卡片集合与顺序已变 → 作废节点定位缓存。
        # 一处覆盖 _delete_user_round / _remove_interject_ghost_card / 截断三条路径。
        logger.debug(
            f"[Delete] _rebuild_batch_cards_from_layout: {len(alive_cards)} alive cards → {new_len} batch slots"
        )

    def _fix_new_card_message_index(self, user_text: str = None):
        """
        为布局中尚未设置 _message_index 的卡片分配正确的 batch index。
        在发送新消息后调用，因为 _append_user_message / _append_assistant_message
        不设置 _message_index（渲染路径 _render_message_to_card 才设置）。

        关键：必须处理所有无 _message_index 的卡片，而非只处理第一个。
        """
        # 收集所有无 _message_index 的卡片（按布局顺序，即时间顺序）
        unassigned = []
        for i in range(self.chat_layout.count()):
            item = self.chat_layout.itemAt(i)
            if not item or not item.widget():
                continue
            widget = item.widget()
            if not isinstance(widget, MessageCard):
                continue
            if getattr(widget, "_is_welcome", False):
                continue
            if getattr(widget, "_message_index", None) is not None:
                continue
            unassigned.append(widget)

        if not unassigned:
            return

        # 构建 _message_batch 中每个 batch 的分配状态。
        # ⚠️「已占用」有两种形态，缺一不可：
        #   1. `_batch_cards[idx]` 非空且含存活卡 —— 正常已渲染批次
        #   2. `_batch_cards[idx] is None` 但留有批次占位 —— **B9 卸载**
        #      （虚拟滚动回收：数据留在 _message_batch，UI 拆成等高占位）
        #
        # 第 2 条是「卡片与对应问题错配」的根因。卸载批次在 _batch_cards 里是
        # None，只按第 1 条判占用就等于把它当成「可认领的空位」，新消息的卡片
        # 会挂到历史批次下标上，连锁三处错：
        #   - `_refresh_all_cards_round_index` 按 batch_idx 回写 `_round_index`
        #     → 删除 / 撤回 / 分支 / 卡片差异全部打到历史轮次
        #   - 重建侧（第 1.5 步 / `_restore_placeholders_in_viewport` /
        #     `_restore_batch_ui`）的 `_batch_cards[idx] is not None` 守卫
        #     永久跳过该批 → 占位永不摘除，历史回答位置一片空白
        #   - `_viewport_batch_range` 同一个 idx 映射到占位与新卡两个布局项
        try:
            placeholders = self._batch_placeholders
        except AttributeError, RuntimeError:
            placeholders = {}
        assigned_batch_indices = set()
        for batch_idx, cards in enumerate(self._batch_cards):
            if cards is not None and len(cards) > 0:
                # 检查 cards 中是否有存活的 widget
                for c in cards:
                    if self._is_widget_alive(c):
                        assigned_batch_indices.add(batch_idx)
                        break
            elif batch_idx in placeholders:
                assigned_batch_indices.add(batch_idx)

        # 对每个未分配的卡片，按角色从后向前在 _message_batch 中找到
        # 未被占用的同角色 batch。
        # 🛡️ 只在**尾部连续未占用段**里找：遇到占用位立即停止，不得跨过它去
        # 认领更早的空位。新消息恒属尾部新增批次，历史下标（无论已渲染、已
        # 卸载，还是尚未渲染）都不该是新卡的归属；跨过占用位继续向前的唯一
        # 结果就是把新卡挂到别的轮次上。
        appended_any = False
        for widget in unassigned:
            target_batch_idx = -1
            turn_id = getattr(widget, "_turn_id", None) if widget.role == "user" else None
            for batch_idx in range(len(self._message_batch) - 1, -1, -1):
                if batch_idx in assigned_batch_indices:
                    break
                batch = self._message_batch[batch_idx]
                if not batch:
                    continue
                if turn_id and engine_messages.user_turn_id(batch[0]) != turn_id:
                    continue
                if batch[0].get("role") == widget.role:
                    target_batch_idx = batch_idx
                    break

            if target_batch_idx >= 0:
                # 找到了未被占用的同角色 batch
                widget._message_index = target_batch_idx
                assigned_batch_indices.add(target_batch_idx)
                if target_batch_idx < len(self._batch_cards):
                    if self._batch_cards[target_batch_idx] is None:
                        self._batch_cards[target_batch_idx] = []
                    if widget not in self._batch_cards[target_batch_idx]:
                        self._batch_cards[target_batch_idx].append(widget)
            else:
                # 没有可匹配的 batch，在末尾追加独占槽位
                new_batch_idx = len(self._message_batch)
                self._message_batch.append([])
                self._batch_cards.append([widget])
                widget._message_index = new_batch_idx
                assigned_batch_indices.add(new_batch_idx)
                appended_any = True

        # 🛡️ 追加空 batch 后必须重建前缀和缓存（长度须 = len(_message_batch)+1）。
        # 漏建会让 _get_user_round_index_for_batch_index 读缓存越界 IndexError
        # （2026-11-06 真机：连续追加两次后点撤销即崩）。循环外一次，O(n)。
        if appended_any:
            self._build_user_prefix_cache()

    @staticmethod
    def _reply_usage(batch, *, prior_turn_cost=None):
        """按本次回复统计。最后一次请求的输入与整批累计输出使用不同口径。

        运行时写入的 ``token_usage.turn_cost`` 是这段 worker 运行累计到该次请求的费用。
        插话切出的后续过程批次应扣除同一运行段前一批的累计费用（prior_turn_cost），
        避免把从第一个提问起的整轮费用重复算到每个被切开的片段上。
        """
        replies = [m for m in batch if m.get("role") == "assistant"]
        if not replies:
            return {}
        usage = {}
        last = replies[-1]
        if cost := (last.get("token_usage") or {}).get("turn_cost"):
            last_usd = cost.get("usd")
            if prior_turn_cost is not None and isinstance(last_usd, (int, float)):
                prior_usd = prior_turn_cost.get("usd")
                if isinstance(prior_usd, (int, float)):
                    usd = last_usd - prior_usd
                    if usd >= 0:
                        cost = {
                            "usd": usd,
                            "estimated": bool(cost.get("estimated") or prior_turn_cost.get("estimated")),
                            "partial": bool(cost.get("partial") or prior_turn_cost.get("partial")),
                        }
            usage["turn_cost"] = cost
        if limit := (last.get("token_usage") or {}).get("limit"):
            usage["limit"] = limit
        if tokens := (last.get("token_usage") or {}).get("input"):
            usage["input"] = tokens
        elif estimate := (last.get("token_usage") or {}).get("estimated_input"):
            usage["estimated_input"] = estimate
        if ttft := replies[0].get("ttft_ms"):
            usage["ttft_ms"] = ttft
        counts = [m.get("token_usage") or {} for m in replies]
        if all(row.get("output") for row in counts):
            usage["output"] = sum(row["output"] for row in counts)
        elif all(row.get("output") or row.get("estimated_output") for row in counts):
            usage["estimated_output"] = sum(row.get("output") or row["estimated_output"] for row in counts)
        else:
            usage["output_bytes"] = sum(
                len(m["content"].encode("utf-8", "replace")) for m in replies if isinstance(m.get("content"), str)
            )
        if all(m.get("elapsed_ms") and m.get("ttft_ms") and m["elapsed_ms"] > m["ttft_ms"] for m in replies):
            usage["generation_ms"] = sum(m["elapsed_ms"] - m["ttft_ms"] for m in replies)
        return usage

    @staticmethod
    def _is_midrun_user(msg):
        """插话用户消息在进入 worker 前不入 PreUserMessage 的普通时间戳链，不带 ts_ms。"""
        return (
            isinstance(msg, dict)
            and msg.get("role") == "user"
            and bool(msg.get("_turn_id"))
            and not msg.get("_hook_event")
            and msg.get("_interject_pending") is not True
            and not msg.get("ts_ms")
        )

    @staticmethod
    def _batch_segment_context(batches, batch, batch_index=None):
        """找到当前批次所在运行段的前一批累计 turn_cost 与所属普通提问的轮次 ID。

        中途插话的用户消息（无 ts_ms 的带 _turn_id 消息）与前后过程消息属于同一次 worker 运行的累计统计，
        不作为新 worker 轮的边界；普通提问（带 ts_ms）是新一轮运行起点，此前的费用不混入本批。
        """
        if not isinstance(batches, (list, tuple)) or not batch:
            return None, None
        idx = batch_index if isinstance(batch_index, int) and 0 <= batch_index <= len(batches) else None
        if idx is None:
            # 用消息对象身份匹配，兼容切片副本且不依赖外部列表对象是否为宿主原件。
            first_obj = next((m for m in batch if isinstance(m, dict)), None)
            idx = next(
                (k for k, item in enumerate(batches) if item and any(m is first_obj for m in item)),
                None,
            )
        if idx is None:
            # 批次不在当前会话列表中（如离屏缓存副本）：不回溯到全局末尾造成未来批次反减自己。
            return None, None
        prior_cost = None
        scan_end = len(batches) if idx is None else max(0, min(idx, len(batches)))
        for i in range(scan_end - 1, -1, -1):
            b = batches[i]
            if not b:
                continue
            first = b[0]
            if first.get("role") == "user":
                if MessageBatchMixin._is_midrun_user(first):
                    continue
                return prior_cost, engine_messages.user_turn_id(first)
            for m in reversed(b):
                if m.get("role") != "assistant":
                    continue
                price = (m.get("token_usage") or {}).get("turn_cost") or {}
                if prior_cost is None and isinstance(price.get("usd"), (int, float)):
                    prior_cost = {
                        "usd": price["usd"],
                        "estimated": bool(price.get("estimated")),
                        "partial": bool(price.get("partial")),
                    }
                break
        # 当前窗口开头本身是一段中段时，退回最近可见 user's 轮次标识。
        for i in range(scan_end - 1, -1, -1):
            b = batches[i]
            if b and b[0].get("role") == "user" and (tid := engine_messages.user_turn_id(b[0])):
                return prior_cost, tid
        return prior_cost, None

    def _restore_meta_from_batch(self, card, batch: list, *, batch_index=None) -> None:
        """从历史消息 batch 中恢复元信息（耗时和 token 消耗）到卡片底部栏"""
        if card.role != "assistant":
            return
        elapsed: float | None = None
        for msg in batch:
            if msg.get("role") == "assistant" and msg.get("elapsed") is not None:
                elapsed = msg["elapsed"]
        prior_cost, segment_turn_id = MessageBatchMixin._batch_segment_context(getattr(self, '_message_batch', None), batch, batch_index)
        if elapsed is None and getattr(card, "_elapsed_start_time", None) is None:
            # 过程片段没有整轮 msg['elapsed']（只有整轮最新回复会回填），
            # 用它包含的各次模型调用 elapsed_ms（含首字与生成）作为本段模型耗时；
            # 页脚生成速度仍按 token_usage 的 generation_ms（剔除首字）计算。
            model_ms = sum(
                float(m["elapsed_ms"]) for m in batch
                if m.get("role") == "assistant" and isinstance(m.get("elapsed_ms"), (int, float)) and m["elapsed_ms"] > 0
            )
            if model_ms > 0:
                elapsed = round(model_ms / 1000, 1)
        if not getattr(card, "_turn_id", None) and segment_turn_id:
            card._turn_id = segment_turn_id
        # 卡片 token 显示与上下文圆环同步：直接用圆环快照的 used_tokens（同一来源），
        # 不再读取落库的 msg["token_usage"]——后者是 worker 侧估算（可能基于压缩后的
        # current_messages），会远小于圆环真实占用，导致重载后卡片显示异常小的数值。
        used = getattr(self, "_reload_ctx_used_tokens", None)
        _reload_sid = getattr(self, "_reload_ctx_sid", None)
        session = self.session_manager.get_current_session()
        sid = getattr(session, "session_id", None) if session else None
        if used is None or _reload_sid != sid:
            # [PERF] P1 首算移出主线程：project_for_ui(8 层 tier)+全量 token 估算
            # 长会话实测 500ms+（watchdog），直调卡重载首帧。丢共享线程池后台算，
            # 用量圆环和历史卡片共享任务；无圆环时经 _reload_ctx_ready 回填。
            # 本次渲染先不带 total（不显示假值），离屏卡由回收重建路径自然带 total。
            self._kick_reload_ctx_snapshot(session, sid)
            used = None
        token_usage = MessageBatchMixin._reply_usage(batch, prior_turn_cost=prior_cost)
        if used is not None and used > 0:
            token_usage["total"] = used
        if elapsed is not None or token_usage:
            card.set_meta_info(elapsed=elapsed, token_usage=token_usage)
        # 延迟刷新分隔点：等父级布局完成后再检查 isVisible()，避免加载时父级隐藏导致误判
        from PyQt5.QtCore import QTimer

        QTimer.singleShot(0, card._refresh_footer_separators)

    def _kick_reload_ctx_snapshot(self, session, sid: Optional[str]) -> None:
        """P1：重载快照首算后台化。单飞守卫 + gen 校验，结果回 _on_reload_ctx_ready。"""
        if session is None or not sid:
            self._reload_ctx_used_tokens = 0
            self._reload_ctx_sid = sid
            return
        ring = self.__dict__.get("context_usage_ring")
        inflight = self.__dict__.get("_ctx_usage_inflight", False)
        if self.__dict__.get("_reload_ctx_inflight_sid") == sid and (not ring or inflight):
            return
        self._reload_ctx_gen = self.__dict__.get("_reload_ctx_gen", 0) + 1
        gen = self._reload_ctx_gen
        self._reload_ctx_inflight_sid = sid
        if ring:
            # 首屏建卡通常先于圆环刷新。已有同一版本的任务时只登记回填，不触发强制重算。
            if not inflight or self._ctx_usage_revision != self._context_usage_revision(session):
                self._refresh_context_usage_indicator(force=True)
            return

        # 未安装圆环的布局仍需独立恢复历史卡片页脚。
        _start_usage_snapshot(self, session, gen, sid, reload=True)

    def _on_reload_ctx_ready(self, gen: int, sid: str, snapshot, error: str):
        """P1：重载快照后台结果落地。gen/会话双校验 → 回填缓存 → 补刷可见卡。"""
        if getattr(self, "_is_destroyed", False):
            return
        if gen != getattr(self, "_reload_ctx_gen", 0):
            return
        self._reload_ctx_inflight_sid = None
        session = self.session_manager.get_current_session()
        cur_sid = getattr(session, "session_id", None) if session else None
        if sid != cur_sid:
            return
        used = 0
        if not error and isinstance(snapshot, dict):
            used = int(snapshot.get("used_tokens", 0) or 0)
        self._reload_ctx_used_tokens = used
        self._reload_ctx_sid = sid
        if used <= 0:
            return
        # 补刷：重跑 _restore_meta_from_batch（此刻缓存命中 → 带 total 渲染）。
        # 只刷存活的可见 assistant 卡；离屏卡由回收重建路径自然带 total。
        # set_meta_info 的 token_usage 仅在 elapsed 非 None 时消费，而历史卡
        # batch 内必带 elapsed，重跑即完整恢复（不新增补刷逻辑）。
        for batch_idx, cards in enumerate(self._batch_cards):
            if not cards or batch_idx >= len(self._message_batch):
                continue
            batch = self._message_batch[batch_idx]
            if not batch:
                continue
            for card in cards:
                try:
                    if card.role != "assistant" or not card.isVisible():
                        continue
                    self._restore_meta_from_batch(card, batch, batch_index=batch_idx)
                except RuntimeError:
                    continue  # 卡片 C++ 侧已销毁（回收竞态）

    def _get_load_msg_extras_fn(self):
        """message_extras 懒读函数（探测式：引擎不支持时返回 None）。"""
        try:
            from ...dependencies import session_queries

            storage = session_queries()
        except Exception:
            return None
        fn = getattr(storage, "load_msg_extras", None)
        return fn if callable(fn) else None

    def _current_session_id_for_extras(self) -> str:
        """当前会话 ID（message_extras 查询键；异常/无会话返回空串）。"""
        try:
            session = self.session_manager.get_current_session()
            return getattr(session, "session_id", "") or ""
        except Exception:
            return ""

    def _render_message_to_card(
        self,
        batches: List[List[Dict[str, Any]]],
        insert_at_top: bool = False,
        batch_offset: int = 0,
        anchor_layout_index: Optional[int] = None,
    ):
        if insert_at_top:
            insert_index = 0
        elif anchor_layout_index is not None:
            # 原位插回（增量恢复路径）：把恢复的批次插到指定布局位置，
            # 而不是追加到末尾导致消息顺序错乱。
            insert_index = max(0, min(anchor_layout_index, self.chat_layout.count()))
        else:
            insert_index = None
        replaced_placeholder = False
        for local_index, batch in enumerate(batches):
            if not batch:
                continue
            role = batch[0].get("role")
            timestamp = batch[0].get("timestamp") or get_default_timestamp()
            model_name = batch[0].get("model_name")
            global_batch_index = batch_offset + local_index
            self._expand_history_at(global_batch_index)
            round_index = self._get_user_round_index_for_batch_index(global_batch_index, batch_offset)

            # 检查该batch是否已经渲染过并且被回收了
            if self._batch_cards[global_batch_index] is not None:
                # 已经渲染过，卡片已经存在，不需要重新创建
                # 但是需要确保已经添加到布局（如果是滚动回来加载更多）
                cards = self._batch_cards[global_batch_index]
                # 🛡️ 自愈 A：批次已有卡片却还挂着占位 = 矛盾态（占位永不摘除会让
                # 该位置多出一块等高空白，且 `_viewport_batch_range` 把它算成同一下标
                # 的第二个映射项）。摘掉占位，本批走「卡片已存在」分支即可。
                try:
                    stale_ph = self._batch_placeholders.pop(global_batch_index, None)
                except AttributeError, RuntimeError:
                    stale_ph = None
                if stale_ph is not None:
                    try:
                        self._batch_placeholder_overhead.pop(global_batch_index, None)
                    except AttributeError, RuntimeError:
                        pass
                    self._remove_placeholder_widget(stale_ph)
                    logger.debug(f"[virtual-scroll] 批次 {global_batch_index} 残留占位已摘除（已有卡片）")
                    if anchor_layout_index is not None:
                        insert_index = self._layout_index_for_batch(global_batch_index)
                if cards and insert_index is not None:
                    for card in cards:
                        if not self._is_widget_alive(card):
                            continue
                        # 🛡️ 自愈 B：卡片自称的下标与本批次不符 = 错配残留（历史版本
                        # 认领逻辑把新卡挂到历史批次上）。此时把卡搬到本批位置等于把
                        # 别的轮次内容挪到这条问题下面 —— 宁可不插，等卡片归属被
                        # `_refresh_all_cards_round_index` 等权威路径修正。
                        owner = getattr(card, "_message_index", None)
                        if owner is not None and owner != global_batch_index:
                            logger.warning(
                                f"[virtual-scroll] 批次 {global_batch_index} 的卡片下标 "
                                f"={owner} 与本批不符，跳过重插（防串到别的问题下）"
                            )
                            continue
                        add_message_to_layout(card, self.chat_layout, insert_index=insert_index)
                        insert_index += 1
                continue

            # 回收和结构重排之间可能出现登记暂时清空、卡片仍留在布局中的
            # 状态。创建前按批次索引核对布局，认领同一条消息，避免再次建卡。
            expected_role = "user" if role == "user" else "assistant"
            existing_cards = []
            for widget in _chat_message_cards(self.chat_layout):
                if (
                    not getattr(widget, "_is_welcome", False)
                    and self._is_widget_alive(widget)
                    and getattr(widget, "_message_index", None) == global_batch_index
                    and getattr(widget, "role", None) == expected_role
                ):
                    if expected_role != "user" or getattr(widget, "_turn_id", None) == engine_messages.user_turn_id(
                        batch[0]
                    ):
                        existing_cards.append(widget)
            if existing_cards:
                self._batch_cards[global_batch_index] = existing_cards
                stale_ph = self._batch_placeholders.pop(global_batch_index, None)
                self._batch_placeholder_overhead.pop(global_batch_index, None)
                if stale_ph is not None:
                    ph_index = self.chat_layout.indexOf(stale_ph)
                    self._remove_placeholder_widget(stale_ph)
                    if ph_index >= 0:
                        insert_index = min(ph_index, self.chat_layout.count())
                if insert_index is not None:
                    for card in existing_cards:
                        self.chat_layout.removeWidget(card)
                        add_message_to_layout(card, self.chat_layout, insert_index=insert_index)
                        insert_index += 1
                continue

            # 普通批次与已有卡片不需要跨服务获取存储和会话。只为带索引的轻量消息补字段。
            if any(isinstance(msg, dict) and "_x_idx" in msg for msg in batch):
                load_fn = self._get_load_msg_extras_fn()
                if load_fn is not None:
                    batch = materialize_batch_with_extras(batch, self._current_session_id_for_extras(), load_fn)

            # 展示索引可直接引用会话中的规范消息。只给真正建卡的批次复制可变数据，
            # 使卡片和插件的 history_loader 可以处理自己的副本，包括嵌套工具参数。
            if isinstance(self._message_batch, RestoredHistoryBatches):
                batch = self._message_batch.copy_for_card(
                    batch,
                    global_batch_index,
                    self.__dict__.get("_prepared_history"),
                    self.session_manager.get_current_session(),
                )
            # 🐛 等高占位归还：卸载时留过占位的批次必须在其原位重建，
            # 否则新卡片会被追加到末尾 → 消息顺序错乱。
            # 同时取回占位高度：新建卡片从最小高度（40px）起步，若不先把
            # 高度撑到占位值，容器总高会在重建瞬间骤降 Σ(H-40) → 上方锚点
            # 补偿算出巨大负 `_delta` 把视口拽走 → 「一滚到底就弹回上方」
            # 并再触发一轮回收的自激回路（T42）。高度在下方把所有卡片建完后
            # 统一还原（`_apply_placeholder_height`）。
            ph_height = 0
            ph_overhead = None
            placeholder = self.__dict__.get("_batch_placeholders", {}).get(global_batch_index)
            reading_offset = self._remember_reading_offset(placeholder) if placeholder is not None else None
            ph = self._take_batch_placeholder(global_batch_index)
            if ph is not None:
                insert_index, ph_height = ph
                if role == "user" and insert_index > 0:
                    # 切页时流式回复留在布局里。即使提问占位仍有效，也不能把
                    # 提问恢复到后续批次（含尚未登记的实时卡）之后。
                    insert_index = min(insert_index, self._layout_index_for_batch(global_batch_index))
                # K（卡片固定开销）与占位高度配套：缺了它，新卡的首次高度上报只能
                # 按「viewer 从 40 起步」记账 → 锚定补偿把视口拽走数百 px。
                ph_overhead = self._pop_batch_overhead(global_batch_index)
            elif anchor_layout_index is not None:
                # 占位可能在收集待恢复批次后失效。传入的布局下标是旧快照，
                # 前面批次重建后会偏移，需依据存活卡片的批次归属重新定位。
                insert_index = self._layout_index_for_batch(global_batch_index)
            cards = []
            if role == "user":
                content = self._sanitize_user_message_for_display(batch[0].get("content", ""))
                user_card = self._append_user_message(
                    content,
                    timestamp=timestamp,
                    scroll=False,
                    insert_index=insert_index,
                    user_round_index=round_index,
                    # 批次重建不改变消息。首次载入由 _load_message_batch 统一更新导航。
                    update_preview=False,
                    image_attachments=batch[0].get("_image_attachments"),
                    source_message=batch[0],
                )
                if user_card:
                    # 设置 message_index 用于卡片差异功能
                    user_card._turn_id = engine_messages.user_turn_id(batch[0])
                    user_card._message_index = global_batch_index
                    cards.append(user_card)
                if insert_index is not None and user_card:
                    insert_index += 1

            if role == "assistant" or role == "tool":
                # 🛡️ batch[0] 可能是 tool 消息，不含 provider_name/model_name
                # 此时需要从 batch 中的 assistant 消息提取
                if role == "assistant" and not batch[0].get("_quote_meta"):
                    provider_name = batch[0].get("provider_name")
                    effective_model_name = model_name
                    history_config_id = batch[0].get("config_id")
                else:
                    provider_name = None
                    effective_model_name = model_name  # 可能在前面已从 assistant 消息提取
                    history_config_id = None
                    for m in batch:
                        if m.get("role") == "assistant" and not m.get("_quote_meta"):
                            if m.get("provider_name"):
                                provider_name = m["provider_name"]
                            if m.get("config_id"):
                                history_config_id = m["config_id"]
                            if not effective_model_name and m.get("model_name"):
                                effective_model_name = m["model_name"]
                            break
                assistant_card = self._append_assistant_message(
                    timestamp=timestamp,
                    scroll=False,
                    insert_index=insert_index,
                    round_index=round_index,
                    model_name=effective_model_name,
                    provider_name=provider_name,
                    config_id=history_config_id,
                )
                if assistant_card:
                    # 设置 message_index 用于卡片差异功能
                    assistant_card._message_index = global_batch_index
                    # 消息源注入：历史消息的身份优先取自带快照，TeamMail 老数据
                    # 从内容前缀解析发送者（详见 message_identity.resolve_for_message）
                    assistant_card._source_message = batch[0]
                    # 前缀和首次达到本轮用户数的位置紧邻所属提问。
                    prefix = self._user_prefix_cache
                    owner = bisect_left(prefix, round_index + 1) - 1
                    if batch[0].get("_quote_meta", {}).get("starts_reply"):
                        assistant_card._turn_id = batch[0]["_quote_delivery_id"]
                    elif 0 <= owner < min(global_batch_index, len(self._message_batch)) and self._message_batch[owner]:
                        assistant_card._turn_id = engine_messages.user_turn_id(self._message_batch[owner][0])
                    cards.append(assistant_card)
                    # 空闲预取也会复用上一条消息的网页。落高可能早于合成，
                    # 预取和手滚必须走同一条正文签收路径，才能将图像交给历史缓存。
                    if (
                        ph is not None
                        and type(assistant_card) is MessageCard
                        and (self._has_recent_user_scroll_input() or self.__dict__.get("_seeding_history"))
                    ):
                        assistant_card.show_history_cover()
                        watch = self.chat_container.__dict__.get("_servo_scroll_watch")
                        if watch is not None and watch.__dict__.get("_mixed_rows") and len(batch) == 1:
                            from ..history_scene import can_reserve

                            if can_reserve(batch[0]):
                                assistant_card._history_cover._reserve_rows = watch._mixed_rows
                        if self.chat_container.__dict__.get("_servo_history_frames"):
                            from ..history_frame import HistoryFrame

                            frame = HistoryFrame.take(placeholder, batch[0])
                            if frame is None and (scene := self.chat_container.__dict__.get("_session_scene")):
                                original = self._message_batch[global_batch_index]
                                if len(original) == 1 and original[0].get("content") == batch[0].get("content"):
                                    frame = scene.retained_body(placeholder, original[0])
                            if frame is not None:
                                assistant_card._history_cover.retain(frame)
                    # 使用辅助函数渲染消息
                    # [T11] 错峰：历史加载时不立即派发全量渲染，避免 N 卡
                    # 同帧重渲压垮 renderer；末尾由 _flush_batch_immediate_renders
                    # 逐卡串行补渲。
                    render_batch_to_assistant_card(assistant_card, batch, immediate_render=False)
                    # 从 batch 中恢复元信息（耗时和 token）
                    self._restore_meta_from_batch(assistant_card, batch, batch_index=global_batch_index)
                    event_bus().publish(
                        "assistant_card.restored",
                        host=self,
                        card=assistant_card,
                        messages=batch,
                        session_id=str(self.__dict__.get("_current_session_id", "") or ""),
                    )
                if insert_index is not None and assistant_card:
                    insert_index += 1

            # 保存卡片引用到 batch_cards
            self._batch_cards[global_batch_index] = cards if cards else None

            # 🐛 高度守恒：把占位高度还给重建出来的卡片（T42）。
            # 新建卡片起步高度是 MessageCard 的最小高度（40px），直接留在布局里
            # 会让容器总高在重建瞬间骤降 —— 上方批次的锚点补偿据此算出巨大的
            # 负 `_delta` 把视口往上拽（「一滚到底就自动弹回上方」），并因视口
            # 落进新的占位区而再触发一轮回收，形成自激循环。
            # 放在卡片全部建完之后：多卡批次要按总高均摊，得先知道张数。
            if ph_height > 0 and cards:
                self._apply_placeholder_height(cards, ph_height, content_overhead=ph_overhead)
                if self.chat_container.isVisible():
                    for card in cards:
                        card.show()
                if reading_offset is not None and len(cards) == 1:
                    # 视口可能整屏落在一个高占位内，此时附近没有旧卡可作锚点。
                    self._viewport_reading_anchor = (cards[0], reading_offset)
                    cards[0].installEventFilter(self)
                replaced_placeholder = True

        if (
            replaced_placeholder
            and self.chat_container.isVisible()
            and (self.__dict__.get("_viewport_reading_anchor") or self._should_follow_bottom())
        ):
            # 新卡已占据布局，但 QScrollArea 要到下一拍才重算容器的真实尺寸。
            # 同步处理本次布局请求，让屏外占位换成卡片与底部跟随在一次绘制前完成。
            if self.chat_layout.isEnabled():
                self.chat_layout.activate()
                QApplication.sendEvent(self.chat_scroll_area, QEvent(QEvent.LayoutRequest))
            else:
                self._pending_history_layout = True

        # 批量处理懒渲染：渲染完所有卡片后再统一触发，避免每次都触发滚动
        # 🛡️ 视口优先（历史加载「卡片一张张慢慢浮现」的根因修复）：
        # 批号升序 = 从最旧到最新，而历史加载后视口 sticky 在**底部**（用户看的
        # 是最新几条）。队列 FIFO 会让用户盯着的那几张排在队尾 —— 每个节拍只
        # 消费约 2 张（16ms 时间片），30 张卡要等约 2.4s 才轮到可见区。
        # 批次**反序**收集 = 最新批次先入队，可见区第一拍就出来，历史方向的卡片
        # 随后安静补齐（用户已滚到底，那些本来就在屏幕外）。
        # ⚠️ 只反批次、不反批内卡片（批内 user/assistant 保持原顺序）。
        # ⚠️ 只在「视口不在加载窗口顶部」时反序：向上翻历史（insert_at_top /
        # 用户已滚离底部）时用户正在看的是**旧**批次，方向必须保持原样。
        #
        # 🐛 反序必须**重排队列**，不能只「反序收集 + 去重追加」。
        # 建卡路径 `_add_chat_widget` 每建一张卡就按**正序**把它 append 进
        # `_pending_lazy_cards`（并顺手置 `_lazy_batch_timer_active`、挂 200ms
        # 首拍）。等走到这里，本批所有卡早已在队列里 —— 原先「反序收集后按
        # id 去重追加」的写法一张都加不进去（id 全命中 existing_ids），反序
        # 整个成死代码：队列保持正序 FIFO，用户盯着的最底部几张排在 20+ 张
        # 队尾，观感即「卡片从上面一张张慢慢浮现」。
        # 现在把「本批新建的卡」按 batch_indices 顺序摘到队首，顺序才真正生效；
        # 不在本批的卡（前几拍遗留）保持原相对顺序排在后面。
        batch_indices = list(range(batch_offset, min(batch_offset + len(batches), len(self._batch_cards))))
        if not insert_at_top and not self._user_intentionally_away_from_bottom:
            batch_indices.reverse()

        fresh = []
        fresh_ids = set()
        for batch_idx in batch_indices:
            cards = self._batch_cards[batch_idx]
            if cards:
                for card in cards:
                    if not isinstance(card, MessageCard) or getattr(card, "_lazy_rendered", False):
                        continue
                    cid = id(card)
                    if cid in fresh_ids:
                        continue
                    fresh.append(card)
                    fresh_ids.add(cid)

        pending_lazy_cards = fresh
        if fresh:
            queue = type(self._pending_lazy_cards)(fresh)
            queue.extend(c for c in self._pending_lazy_cards if id(c) not in fresh_ids)
            self._pending_lazy_cards = queue

        # 批量触发懒渲染，使用延迟加载减少卡顿
        if pending_lazy_cards and not self._lazy_batch_timer_active:
            self._lazy_batch_timer_active = True
            _schedule_lazy_batch(self, 0)
            # [T11] 错峰补渲：上一轮 immediate 降级的卡片在本批懒渲染启动后
            # 逐个（间隔 80ms）补派全量渲染——19 卡同帧重渲是崩溃链第一环。
            QTimer.singleShot(50, lambda: self._flush_batch_immediate_renders(pending_lazy_cards))

    # 渲染配额打点的最小间隔（秒）：事件密集（滚动/懒渲染/回收）时避免刷屏
    RENDER_QUOTA_LOG_MIN_INTERVAL = 2.0

    def _log_render_quota(self, reason: str) -> None:
        """渲染配额 / 池化占用打点（自带 2s 节流）。

        用于回答"加载大会话内存为什么涨"：并发渲染页数是否超配额、批次是否
        没被回收、复用池里囤了多少常驻 Chromium 实例。
        日志形如：
        ``[render-quota] <reason> rendered=… quota=… global=…/… batches=总/非空
        pool(full/light)=…/… stats={…}``
        """
        now = time.time()
        if now - getattr(self, "_last_quota_log_at", 0.0) < self.RENDER_QUOTA_LOG_MIN_INTERVAL:
            return
        self._last_quota_log_at = now
        try:
            from ..webview_pool import WebViewPool

            pool = WebViewPool.get_instance()
            stats = pool.stats
            pool_full, pool_light = pool.size(light=False), pool.size(light=True)
        except Exception:
            stats, pool_full, pool_light = {}, -1, -1
        try:
            batches = getattr(self, "_batch_cards", None) or []
            non_empty = sum(1 for b in batches if b)
            # 滚动/懒渲染/回收都会触发（2s 节流），INFO 下打包版也会持续落盘；
            # 这是开发期内存观测点，降到 DEBUG。
            logger.debug(
                f"[render-quota] {reason} rendered={self._rendered_card_count} "
                f"quota={self._effective_max_rendered_cards()} "
                f"global={memory_governor._global_rendered_pages}/{memory_governor._MAX_GLOBAL_RENDERED_PAGES} "
                f"batches={len(batches)}/{non_empty} "
                f"pool(full/light)={pool_full}/{pool_light} stats={stats}"
            )
        except Exception:
            pass

    def _flush_batch_immediate_renders(self, cards) -> None:
        """逐卡错峰补派全量渲染（T11）。

        历史会话加载路径把 render_batch_to_assistant_card 的 immediate 渲染
        降级（immediate_render=False），各卡只启内部合并定时器；本方法在懒渲染
        队列启动后按 80ms 间隔串行触发每张卡的全量渲染——N 卡同帧重渲会把
        renderer 的 layout 压力集中到一帧（09-16 崩溃链第一环：19 卡同帧
        终渲染 + renderer 自杀）。

        容错：已销毁卡（sip 删除 / RuntimeError）跳过，不影响后续卡片。
        """
        for index, card in enumerate(list(cards or [])):
            try:
                if not self._is_widget_alive(card):
                    continue

                def _render_one(c=card) -> None:
                    try:
                        if not self._is_widget_alive(c):
                            return
                        viewer = getattr(c, "viewer", None)
                        if viewer is None or memory_governor._is_sip_deleted(viewer):
                            return
                        # 已验证正文像素且没有新内容时，不再让兜底补渲占用首屏队列。
                        if (
                            viewer.__dict__.get("_paired_surface")
                            and viewer.__dict__.get("_history_frame_verified")
                            and not viewer._streaming
                            and not viewer._render_deferred
                            and not viewer._needs_full_render
                            and not viewer._lazy_markdown_cb
                        ):
                            return
                        viewer._schedule_render(immediate=True)
                    except RuntimeError:
                        pass
                    except AttributeError:
                        pass

                # 首张立即（已在 50ms 延迟后），其余按 80ms 递增串行
                QTimer.singleShot(index * 80, _render_one)
            except Exception:
                continue

    def _reuse_distant_history_page(self, card):
        """拖到历史远端时，将保留区外已落定的网页交给即将显示的回复。"""
        from ..webview_pool import WebViewPool

        pool = WebViewPool.get_instance()
        from ..servo_view import chat_servo_owner

        if not pool.enabled or card.role != "assistant":
            return
        from ..history_scene import raster_history

        allow_raster = raster_history(card)
        if pool.size() and pool.can_reuse_chat(chat_servo_owner(card), allow_raster=allow_raster):
            return
        viewport = self._viewport_batch_range()
        idx = getattr(card, "_message_index", None)
        if viewport is None or idx is None:
            return
        buffer = self._virtual_buffer_batches()
        handoff = self.chat_container.__dict__.get("_servo_history_frames")
        if not viewport[0] <= idx <= viewport[1]:
            # 预取同样消耗网页配额。先从行进反方向交接已落定的实例，
            # 不等超限后再创建、销毁整套绘图上下文。
            if self.chat_container.__dict__.get("_retained_handoff") and card.__dict__.get("_history_cover"):
                buffer = max(buffer, 14)
            if not handoff or self._batch_distance(idx, viewport) > buffer:
                return
        indices = range(self.chat_layout.count())
        direction = -1 if idx < viewport[0] else 1 if idx > viewport[1] else 0
        area = self.chat_scroll_area
        height = area.viewport().height()
        top = area.verticalScrollBar().value()
        fast = direction and self._history_lookahead(height, direction) > 2 * height
        if handoff:
            if not (fast and self.chat_container.__dict__.get("_servo_paired_surface")):
                buffer = max(*self._restore_batch_margins(*viewport))
            if idx < viewport[0]:
                indices = reversed(indices)
        for i in indices:
            candidate = self.chat_layout.itemAt(i).widget()
            if not isinstance(candidate, MessageCard) or candidate.role != "assistant":
                continue
            source = getattr(candidate, "_message_index", None)
            if source is None:
                continue
            # 只从行进反方向借页。按真实矩形保留半屏回旋空间，避免前方
            # 连续短气泡把对称的批数保护区撑大，导致预取不停新建网页。
            if fast and self.chat_container.__dict__.get("_servo_paired_surface"):
                margin = height // 2
                if (
                    self.chat_container.__dict__.get("_retained_handoff")
                    and getattr(candidate.viewer, "_history_frame_verified", False)
                    and getattr(candidate.viewer, "_reserve_rows", 0)
                ):
                    margin = 0
                behind = (
                    source > viewport[1] and candidate.y() >= top + height + margin
                    if direction < 0
                    else source < viewport[0] and candidate.y() + candidate.height() <= top - margin
                )
                if not behind or self._batch_must_stay_loaded(source):
                    continue
            elif self._batch_is_protected(source, viewport, buffer):
                continue
            cards = self._batch_cards[source]
            if (
                cards
                and len(cards) == 1
                and cards[0] is candidate
                and not candidate._streaming
                and getattr(candidate.viewer, "_is_js_ready", False)
                and self._batch_fully_rendered(cards)
            ):
                view = candidate.viewer
                if view.__dict__.get("_raster_canvas") and not allow_raster:
                    continue
                cover = card.__dict__.get("_history_cover")
                if cover is not None and view.__dict__.get("_scene_replay") and not view._frames_paused:
                    cover.prepare_transfer(candidate, card)
                    batched = view.__dict__.get("_script_batch") and cover.__dict__.get("_reserve_rows")
                    if batched:
                        view._history_scripts = []
                    view._history_transfer = True
                    try:
                        # 原卡退出和等高占位接替只提交一次布局，不暴露移除后的中间高度。
                        sparse = view.__dict__.get("_sparse_canvas")
                        with _defer_placeholder_layout(self) if sparse else contextlib.nullcontext():
                            self._unload_batch(source)
                            if fast and self.chat_container.__dict__.get("_session_replay"):
                                self._park_previous_question(source, direction, top, height)
                    except BaseException:
                        if batched:
                            view._finish_history_transfer()
                        raise
                    finally:
                        view.__dict__.pop("_history_transfer", None)
                    return view if batched else None
                self._unload_batch(source)
                return
        # 整组都在途时，远端预取等一拍再试，避免为第九页新建物理画布。
        # 到达一屏内、减速或停滚即解除限制，视口内的建卡从不等待名额。
        if fast and self.chat_container.__dict__.get("_frame_budget"):
            gap = max(card.y() - top - height, top - card.y() - card.height())
            if gap > height and self._rendered_card_count >= min(8, self._effective_max_rendered_cards()):
                return False

    def _park_previous_question(self, source, direction, top, height):
        """转交网页时一并回收后方相邻问题，避免短文本编辑器一直堆到停滚。"""
        index = source - 1
        if index < 0 or self._batch_must_stay_loaded(index):
            return
        cards = self._batch_cards[index]
        if not cards or len(cards) != 1 or cards[0].role != "user":
            return
        card = cards[0]
        if not self._is_widget_alive(card):
            return
        behind = card.y() >= top + height if direction < 0 else card.y() + card.height() <= top
        if not behind:
            return
        from ..session_scene import StaticQuestion

        messages = self._message_batch[index]
        if len(messages) == 1 and StaticQuestion.eligible(messages[0]) and StaticQuestion.can_capture(card):
            self._unload_batch(index)

    def _process_next_lazy_batch(self):
        """滚动期间给输入与绘制留出时间，首屏加载沿用较大的渲染预算。"""
        # 🐛 懒渲染每拍都续期跳转锁：大卡片（单条 3000px+、几十张）建 viewer 的
        # 排队时长轻松超过任何固定窗口，续期才能保证「队列还在跑 → 锁还活着」。
        self._extend_jump_scroll_lock()

        if not self._pending_lazy_cards:
            # [计数自愈] 切会话/清空聊天区后 drain 常从「队列已空」进入：
            # 计数被归零时按实况校准（条件守门，常态零成本），否则配额
            # 淘汰永远不会被调度（死锁）。
            if self._rendered_card_count == 0 and self._batch_cards:
                self._recount_rendered_after_lazy("lazy-empty")
            self._loading_session = False
            self._lazy_batch_timer_active = False
            return

        scrolling = self._has_recent_user_scroll_input()
        # 给首屏正文、输入和页面回报预留同一帧内的时间，避免连续建卡占满 16ms。
        deadline = time.perf_counter() + (_SCROLL_RENDER_BUDGET_S if scrolling else 0.007)
        new_count = 0
        attempted = False
        # 每次只消费进入本拍时的队列快照。不可见卡片的 ensure_rendered 会
        # 设置 _render_deferred 并返回，必须重新留队等待窗口恢复，否则它会
        # 从队列消失并永久停留在空白占位态。
        pending_this_tick = len(self._pending_lazy_cards)
        processed_this_tick = 0
        retry_history = False
        while self._pending_lazy_cards and processed_this_tick < pending_this_tick:
            queue = self._pending_lazy_cards
            card = queue.popleft() if isinstance(queue, _LazyCardQueue) else queue.pop(0)
            processed_this_tick += 1
            if self._is_widget_alive(card) and not getattr(card, "_lazy_rendered", False):
                attempted = True
                transfer = None
                if scrolling and self.__dict__.get("_history_drag_full") and not self.__dict__.get("_thumb_dragging"):
                    cover = card.__dict__.get("_history_cover")
                    if (
                        cover is not None
                        and cover._frame is not None
                        and not card.__dict__.get("_scene_replayed")
                        and self.chat_container.__dict__.get("_scene_replay")
                    ):
                        from ..history_scene import replay_while_moving

                        if replay_while_moving(self, card, cover):
                            card._scene_replayed = True
                            continue
                    transfer = self._reuse_distant_history_page(card)
                    if transfer is False:
                        retry_history = True
                        self._pending_lazy_cards.append(card)
                        continue
                try:
                    card.ensure_rendered()
                finally:
                    if transfer is not None:
                        transfer._finish_history_transfer()
                if not getattr(card, "_lazy_rendered", False) and getattr(card, "_render_deferred", False) is True:
                    self._pending_lazy_cards.append(card)
                    if time.perf_counter() >= deadline:
                        break
                    continue
                search_query = self.__dict__.get("_message_search_query", "")
                if search_query:
                    try:
                        card.apply_search_highlight(search_query)
                    except AttributeError, RuntimeError:
                        pass
                new_count += _rendered_web_pages(card)
            if time.perf_counter() >= deadline:
                break

        if not self._pending_lazy_cards and (resume := self.__dict__.pop("_after_history_drain", None)):
            QTimer.singleShot(0, resume)
        if not attempted:
            if self._pending_lazy_cards:
                _schedule_lazy_batch(self, 0)
            else:
                if self._rendered_card_count == 0 and self._batch_cards:
                    self._recount_rendered_after_lazy("lazy-filtered")
                self._loading_session = False
                self._lazy_batch_timer_active = False
            return

        if new_count > 0:
            self._sync_global_rendered_pages(self._rendered_card_count + new_count)
            if self._rendered_card_count > self._effective_max_rendered_cards():
                QTimer.singleShot(0, lambda: self._recycle_lru_batches())

        # 批次全部渲染完成，统一更新滚动
        # 🐛 修复：用户已主动滚离底部时禁止在此强制置底——否则向上滚动
        # 到顶加载历史批次时，懒渲染完成会把视口拉回底部（滚轮自动置底回归）。
        # ⚠️ 本处是**直写** setValue(maximum)，不经 `_do_scroll_to_bottom`，
        # 因此必须自己过 `_should_follow_bottom()`（含跳转锁）：跳转后目标批次
        # 的重建卡正是从这里被懒渲染，漏守卫就会把刚落好的视口拽回底部。
        if self._loading_session and self._should_follow_bottom():
            scroll_bar = self.chat_scroll_area.verticalScrollBar()
            if not self._initial_scroll_to_bottom or self._is_view_at_bottom():
                with self._programmatic_scroll():
                    scroll_bar.setValue(scroll_bar.maximum())
                self._initial_scroll_to_bottom = True

        # 滚动时尽快接上下一张；首屏批量建 viewer 时留时间给 Chromium 完成初始化。
        if self._pending_lazy_cards:
            # 隐藏标签页不能继续轮询。showEvent 会调用
            # _resume_pending_lazy_cards，在页面真正可见后恢复 drain。
            if not self._is_lazy_render_page_active():
                self._lazy_batch_timer_active = False
                return
            # 已经有进展时尽快续建；全部因隐藏而推迟时保留退避。
            delay = 12 if scrolling else 16
            progressed = len(self._pending_lazy_cards) < pending_this_tick
            if progressed and scrolling and getattr(self.__dict__.get("chat_container"), "_retained_handoff", False):
                delay = 0
            _schedule_lazy_batch(self, delay if progressed or retry_history else 80)
        else:
            finished_initial_load = self._loading_session
            self._loading_session = False
            # [计数自愈] 懒渲染 drain 完成是「渲染收口」的唯一时点：按
            # `_batch_cards` 实况重算计数，超配额时调度淘汰。
            self._recount_rendered_after_lazy("lazy-drained")
            # 懒渲染队列排空：打一次配额/池化占用（加载大会话的观测点）
            self._log_render_quota("lazy-drained")
            self._lazy_batch_timer_active = False
            # 🐛 修复：所有懒渲染批次完成后，卡片仍在异步报告高度，
            # layout 持续扩展但不再触发滚底。用 sticky 模式在接下来
            # 900ms 内持续滚动到底部，覆盖卡片异步高度上报期。
            # 但用户已主动滚离底部时跳过——否则向上滚动加载历史批次
            # 完成后会把视口强制拉回底部（滚轮自动置底回归）。
            if finished_initial_load and self._initial_scroll_to_bottom and self._should_follow_bottom():
                # [风暴主修 1a] 落高期高度合并：置底窗内开启批量提交，40 卡落高
                # 从「40×N 次布局+贴底」收敛为 flush 每轮一次布局一次贴底。
                # 收尾靠 batch 自身 idle（150ms 无 submit 自动 end），落高停止
                # 即自动收尾，无需手动对齐 sticky 时限；重复 begin 幂等续期。
                _lazy_batch = self._ensure_height_batch()
                if _lazy_batch is not None:
                    _lazy_batch.begin()
                self._scroll_to_bottom(sticky_ms=900)

    def _is_lazy_render_page_active(self) -> bool:
        """判断当前窗口是否适合创建正文 viewer。"""
        try:
            if self.__dict__.get("_chat_page_hidden", False):
                return False
        except AttributeError, RuntimeError:
            pass
        widget_lifecycle_known = False
        try:
            visible = self.isVisible()
            widget_lifecycle_known = True
            if not visible:
                return False
        except AttributeError, RuntimeError:
            # 裸实例单测没有 QWidget 生命周期，沿用原有 drain 行为。
            pass
        if not widget_lifecycle_known:
            return True
        try:
            return bool(self._is_tab_active())
        except AttributeError, RuntimeError:
            return True

    def _resume_pending_lazy_cards(self) -> None:
        """窗口恢复可见后重新启动仍未渲染的卡片队列。"""
        if not self._pending_lazy_cards or self._lazy_batch_timer_active:
            return
        if not self._is_lazy_render_page_active():
            return
        self._lazy_batch_timer_active = True
        _schedule_lazy_batch(self, 0)
