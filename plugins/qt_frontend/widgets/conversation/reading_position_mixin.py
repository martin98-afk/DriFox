# -*- coding: utf-8 -*-
"""会话阅读位置 Mixin（OpenAIChatToolWindow 拆分 2/N）。

按会话记住/恢复滚动阅读位置：视口首条可见消息 + 相对偏移（含折叠占位展开）。
"""
from __future__ import annotations

import time

from ..chat_viewport import reading_bounds
from ..message_card import MessageCard


def _chat_layout_widgets(layout, lower, upper, placeholders):
    """原生布局只跳过已验证的屏外占位块，卡片与自定义布局仍按顺序读取。"""
    if callable(getattr(type(layout), "message_widgets", None)):
        nearby = getattr(type(layout), "widgets_near", None)
        return nearby(layout, lower, upper, placeholders) if nearby else layout.message_widgets()
    items = (layout.itemAt(i) for i in range(layout.count()))
    return (item.widget() for item in items if item)


def _chat_layout_geometry(layout, lower, upper, placeholders, *, reading=False):
    """实时读取几何，先过滤离屏项，避免逐项跨生成器传递。

    布局传播期间位置可能乱序，不能在首个越界项停止。找到有高度的批次前
    保留离屏项，让调用者仍能区分全零布局和仅可视范围内的零高批次。
    """
    ph_by_widget = None
    native = callable(getattr(type(layout), "message_widgets", None))
    # 阅读定位不判断整张表是否零高，首个屏外项也可以跳过。
    has_height = reading
    for widget in _chat_layout_widgets(layout, lower, upper, placeholders):
        if widget is None:
            continue
        if native or reading:
            top = widget.y()
            if has_height and top > upper:
                continue
            height = widget.height()
        else:
            # 插件自定义布局沿用原有 Qt geometry 口径。
            rect = widget.geometry()
            top, height = rect.top(), rect.height()
            if has_height and top > upper:
                continue
        if has_height and top + height <= lower:
            continue
        idx = None
        if placeholders and not (native and type(widget) is MessageCard):
            # 原生消息卡的序号来自卡片本身，不能为它反向扫描整份占位表。
            # 批次前插、撤销和驻留恢复都可能改变编号。只接受当前表确认的提示，
            # 旧控件及自定义布局仍按对象身份查找，几何始终实时读取。
            hint = getattr(widget, "_placeholder_batch_hint", None) if native else None
            if hint is not None and placeholders.get(hint) is widget:
                idx = hint
            else:
                if ph_by_widget is None:
                    ph_by_widget = {id(w): i for i, w in placeholders.items()}
                idx = ph_by_widget.get(id(widget))
                if idx is not None and native and hint is not None:
                    widget._placeholder_batch_hint = idx
        if idx is None and (not reading or isinstance(widget, MessageCard)):
            idx = getattr(widget, "_message_index", None)
        if idx is not None and height > 0:
            has_height = True
        yield widget, top, height, idx


def _visible_card_top(host, card, top, bottom):
    """过滤已回收、驻留隐藏或离屏的卡片，锚点和下一批候选共用同一口径。"""
    try:
        if host._is_widget_alive(card) and card.parentWidget() is host.chat_container and card.isVisible():
            y = card.y()
            if y < bottom and y + card.height() > top:
                return y
    except RuntimeError:
        pass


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
                    (y := _visible_card_top(self, card, top, bottom)) is None
                    or card.role != "assistant" or not card.is_layout_height_settled() or card._streaming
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
                self._viewport_reading_anchor = (card, y - origin)
                return
        if reading is not None:
            card = reading[0]
            if (y := _visible_card_top(self, card, top, bottom)) is not None:
                self._viewport_reading_anchor = (card, y - origin)
                return
            self._forget_reading_offset()

        candidates = self.__dict__.get("_scroll_anchor_candidates") or ()
        for card in reversed(candidates) if prefer_bottom else candidates:
            if (y := _visible_card_top(self, card, top, bottom)) is not None:
                card.installEventFilter(self)
                self._viewport_reading_anchor = (card, y - origin)
                return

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
        if bottom <= top:
            return
        for widget, y, _, idx in _chat_layout_geometry(
            self.chat_layout, top, bottom - 1, self._batch_placeholders, reading=True
        ):
            if idx is None or not widget.isVisible():
                continue
            if span := widget.__dict__.get("_history_span"):
                count, step = span
                # 上沿落在行尾间距时，下一条消息才是首个可见批次。
                gap = max(0, self.chat_layout.spacing())
                row = min(count - 1, max(0, (top - y + gap) // step))
                idx += row
                y += row * step
                if y >= bottom:
                    continue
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
