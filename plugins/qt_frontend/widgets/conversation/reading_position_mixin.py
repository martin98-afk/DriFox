# -*- coding: utf-8 -*-
"""会话阅读位置 Mixin（OpenAIChatToolWindow 拆分 2/N）。

按会话记住/恢复滚动阅读位置：视口首条可见消息 + 相对偏移（含折叠占位展开）。
"""
from __future__ import annotations

import time

from ..chat_viewport import reading_bounds
from ..message_card import MessageCard


class ReadingPositionMixin:

    def _mixed_scroll_body(self):
        body = self.__dict__.get("chat_container")
        motion = self.__dict__.get("_history_motion")
        if (
            motion
            and motion[1] > 0
            and body is not None
            and body.__dict__.get("_frame_budget")
            and not self.__dict__.get("_jump_token")
            and not self.__dict__.get("_thumb_dragging")
        ):
            return body

    def _mixed_height_anchor(self):
        """落高和滚动共用已经选定的锚点，过期或已回收的卡交回默认算法。"""
        reading = self.__dict__.get("_viewport_reading_anchor")
        if not reading or self.__dict__.get("_jump_token") or self.__dict__.get("_thumb_dragging"):
            return
        # 普通滚轮和非混排历史没有 _history_motion。上翻时也要沿用阅读卡，
        # 否则批量落高按顶部估高卡再定位一次，会撤销 rangeChanged 刚做的补偿。
        body = self.__dict__.get("chat_container") if self.__dict__.get("_history_wheel_up") else self._mixed_scroll_body()
        card = reading[0]
        if body is not None and self._is_widget_alive(card) and card.parentWidget() is body and card.isVisible():
            return card

    def _capture_scroll_reading_anchor(self, *, prefer_bottom: bool = False) -> None:
        """按当前滚动值维护锚点，优先复用视口卡片避免滚轮热路径全表扫描。"""
        bar = self.chat_scroll_area.verticalScrollBar()
        origin = bar.value()
        top, bottom = reading_bounds(self, origin)
        reading = self.__dict__.get("_viewport_reading_anchor")
        # 混排上滚优先稳住已经排完、仍在视口里的回复。刚进入上沿的
        # 估高卡可能继续缩短，不能把它的高度误差传给下面的可读文字。
        if (
            not prefer_bottom
            and origin > 0
            and (body := self._mixed_scroll_body()) is not None
            and getattr(body.__dict__.get("_servo_scroll_watch"), "_mixed_rows", 0)
        ):
            for card in reversed(self.__dict__.get("_scroll_anchor_candidates") or ()):
                if (
                    not self._is_widget_alive(card) or card.parentWidget() is not body
                    or card.role != "assistant" or not card.isVisible()
                    or card.y() >= bottom or card.y() + card.height() <= top
                    or not card.is_layout_height_settled() or card._streaming
                ):
                    continue
                view = card.viewer
                if (
                    view is None or not view.__dict__.get("_frame_budget")
                    or view.page().__dict__.get("_history_cover") is not None
                    or view._image.isNull() or view.visibleRegion().isEmpty()
                ):
                    continue
                if reading is None or reading[0] is not card:
                    self._forget_reading_offset()
                    card.installEventFilter(self)
                self._viewport_reading_anchor = (card, card.y() - origin)
                return
        if reading is not None:
            card = reading[0]
            try:
                if (
                    self._is_widget_alive(card)
                    and card.parentWidget() is self.chat_container
                    and card.y() + card.height() > top
                    and card.y() < bottom
                ):
                    self._viewport_reading_anchor = (card, card.y() - origin)
                    return
            except RuntimeError:
                pass
            self._forget_reading_offset()

        candidates = self.__dict__.get("_scroll_anchor_candidates", ()) or ()
        ordered = reversed(candidates) if prefer_bottom else candidates
        for card in ordered:
            try:
                if (
                    self._is_widget_alive(card)
                    and card.parentWidget() is self.chat_container
                    and card.isVisible()
                    and card.y() + card.height() > top
                    and card.y() < bottom
                ):
                    self._viewport_reading_anchor = (card, card.y() - origin)
                    card.installEventFilter(self)
                    return
            except RuntimeError:
                continue

        # 首次进入视口或快速跨过缓存候选时，偶尔全量找一次。后续输入会复用
        # 当前锚点，滚动同步拍再刷新候选列表。
        now = time.monotonic()
        if now - self.__dict__.get("_scroll_anchor_full_scan_at", 0.0) >= 0.1:
            self._scroll_anchor_full_scan_at = now
            self._remember_reading_offset(None, prefer_bottom=prefer_bottom)

    def _save_session_reading_position(self):
        sid = self.__dict__.get("_displayed_session_id")
        if not sid:
            return
        positions = self.__dict__.setdefault("_session_reading_positions", {})
        if self._should_follow_bottom() or self._is_view_at_bottom():
            positions.pop(sid, None)
            return
        position = self._viewport_reading_position()
        if position is not None:
            idx, offset = position
            from ...dependencies import constants

            positions.pop(sid, None)
            positions[sid] = (idx, self._reading_message_key(self._message_batch[idx][0]), offset)
            if len(positions) > constants.MAX_SESSION_CARD_CACHE_SIZE:
                del positions[next(iter(positions))]

    def _viewport_reading_position(self):
        """按当前布局读取视口第一条消息及其相对上沿的偏移，含未拆开的占位。"""
        origin = self.chat_scroll_area.verticalScrollBar().value()
        top, bottom = reading_bounds(self, origin)
        placeholders = {w: idx for idx, w in self._batch_placeholders.items()}
        for i in range(self.chat_layout.count()):
            widget = self.chat_layout.itemAt(i).widget()
            if widget is None or not widget.isVisible():
                continue
            y = widget.y()
            if y + widget.height() <= top or y >= bottom:
                continue
            if isinstance(widget, MessageCard):
                idx = getattr(widget, "_message_index", None)
            else:
                idx = placeholders.get(widget)
                span = widget.__dict__.get("_history_span")
                if idx is not None and span:
                    count, step = span
                    # 上沿落在行尾间距时，下一条消息才是首个可见批次。
                    gap = max(0, self.chat_layout.spacing())
                    row = min(count - 1, max(0, (top - y + gap) // step))
                    idx += row
                    y += row * step
            if isinstance(idx, int) and 0 <= idx < len(self._message_batch) and self._message_batch[idx]:
                return idx, y - origin

    def _saved_session_reading_position(self, sid):
        position = self.__dict__.get("_session_reading_positions", {}).get(sid)
        if position is None:
            return
        idx, key, offset = position
        if idx >= len(self._message_batch):
            return
        batch = self._message_batch[idx]
        if not batch or self._reading_message_key(batch[0]) != key:
            return None
        return idx, offset

    def _restore_session_reading_position(self, position) -> bool:
        """恢复离底阅读位置；成功恢复返回 True。"""
        if position is None:
            return False
        idx, offset = position
        self._restore_batch_ui(idx)
        cards = self._batch_cards[idx]
        if cards and self._is_widget_alive(cards[0]):
            # 恢复的是离底阅读位置：同步恢复「用户在看历史」的意图。切走时
            # _reset_bottom_follow 会清掉 away；不恢复的话跳转锁收起或目标卡
            # 解锁后，后台流式新内容会立刻把视口拽回底部（切回后台运行中
            # 会话时阅读位置被拉走）。
            self._history_wheel_up = True
            self._user_intentionally_away_from_bottom = True
            self.chat_layout.activate()
            self._start_question_card_jump(cards[0], offset)
            return True
        return False
