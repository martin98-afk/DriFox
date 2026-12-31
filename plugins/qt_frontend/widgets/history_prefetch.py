"""首屏落定后，用空闲配额准备历史方向的第一组真实页面。"""

import os
import sys
from functools import partial
from weakref import ref

from PyQt5 import sip
from PyQt5.QtCore import QTimer

from .servo_features import history_frames_enabled


def initial_run(window):
    """首次打开长历史时，按页面配额组装连续的普通问答，最靠近底部的回复先派发。"""
    if "DRIFOX_FIRST_PAINT_BATCHES" in os.environ or os.getenv("DRIFOX_SESSION_SCENE") == "0":
        return 0
    from .card_render_core import _qt_renderer_enabled
    from .history_scene import can_reserve
    from .servo_view import _canvas_options

    batches = window._message_batch
    if len(batches) <= window._initial_visible_batch_count or window.__dict__.get("_message_search_query"):
        return 0
    if not _canvas_options(sys.platform, os.getenv("DRIFOX_SERVO_SHARED_CANVAS")) or _qt_renderer_enabled():
        return 0
    if not window.chat_container.devicePixelRatioF().is_integer() or not window._is_lazy_render_page_active():
        return 0
    # 不提高原配额，也不提前建工具、图片或链接卡。最多触及一个共享表面。
    # Windows 的可移植像素行需要经 CPU 复制，首拍只提交同一脚本组的四页。
    # 其余页面仍由空闲预取按视口距离推进，避免远页占用首屏的排版和读回时间。
    limit = min(4 if sys.platform == "win32" else 8, window._effective_max_rendered_cards())
    if limit < 2:
        return 0
    pairs = 0
    for i in range(len(batches) - 1, 0, -2):
        user, reply = batches[i - 1], batches[i]
        if (
            len(user) != 1 or len(reply) != 1 or not isinstance(user[0], dict) or not isinstance(reply[0], dict)
            or user[0].get("role") != "user" or not isinstance(user[0].get("content"), str)
            or user[0].get("_image_attachments") or not can_reserve(reply[0])
        ):
            break
        # 多行长正文不能同时用 40px 骨架代替多张占位，否则远端页面也会
        # 被当成首屏。保持正常的尾轮优先加载，邻页按实际滚动范围逐张补齐。
        if sys.platform == "win32" and len(reply[0]["content"]) > 256:
            break
        pairs += 1
        if pairs >= limit:
            break
    return pairs * 2 if pairs >= 2 else 0


def _bank_page(window, viewport, start, depth):
    """把首屏保护区之外的一张已验收页面交给会话，再借同一个宿主页准备远端。"""
    from ..main_widget import _defer_placeholder_layout
    from .history_scene import can_reserve

    above, _ = window._restore_batch_margins(*viewport)
    if sys.platform == "win32":
        # 与回收器的近邻保留范围一致，避免为远端截图拆掉刚预建的可交互页面。
        reserve = window.chat_container.__dict__.get("_seed_reserve", 0)
        above = max(above, window._virtual_buffer_batches() + 2 * reserve)
    # 绝不触碰恢复圈。会话场景保存的是同一个等高槽位的真实像素。
    for index in range(start - above - 1, max(-1, start - depth - 1), -1):
        cards = window._batch_cards[index]
        batch = window._message_batch[index]
        if not cards or len(cards) != 1 or len(batch) != 1 or not can_reserve(batch[0]):
            continue
        card = cards[0]
        if not window._is_widget_alive(card) or window._batch_must_stay_loaded(index):
            continue
        view = card.__dict__.get("viewer")
        if (
            view is None or sip.isdeleted(view) or view.__dict__.get("_history_frame_verified") is False
            or not card.visibleRegion().isEmpty() or not window._batch_fully_rendered(cards)
            or not view._is_js_ready or view._band_pending is not None or card.underMouse() or card.hasFocus()
            or view.__dict__.get("_has_charts") or view.__dict__.get("_exporting_image")
            or view.page().__dict__.get("_history_cover") is not None
            or card.error or not view.__dict__.get("_settled_canvas")
            or view._image_y or view.hasFocus() or view.page().selectedText()
        ):
            continue
        control = view.__dict__.get("_canvas_visibility")
        parked = control is not None and control.has_snapshot()
        if view._image.isNull():
            if not parked or control._frozen is None or not control._frozen.matches(view):
                continue
        elif not parked and view._image_generation != view._frame_generation:
            continue
        with _defer_placeholder_layout(window):
            window._unload_batch(index)
        slot = window._batch_placeholders.get(index)
        scene = window.chat_container.__dict__.get("_session_scene")
        if slot is not None and scene is not None and id(slot) in scene.store.items:
            scene.prepared += 1
            return True
        return False
    return False


class _HistoryTarget:
    """驻留会话会复用同一个窗口和容器，回调还要核对当前显示的会话。"""

    __slots__ = ("owner", "body", "session_id")

    def __init__(self, chat):
        self.owner = ref(chat)
        self.body = ref(chat.chat_container)
        self.session_id = chat.__dict__.get("_displayed_session_id")

    def window(self):
        window = self.owner()
        body = self.body()
        if (
            window is None
            or sip.isdeleted(window)
            or body is None
            or sip.isdeleted(body)
            or window.__dict__.get("_is_destroyed")
            or window.__dict__.get("_chat_page_hidden")
            or window.__dict__.get("_displayed_session_id") != self.session_id
            or window.chat_container is not body
            or not window._history_drag_full
            or window.__dict__.get("_thumb_dragging")
        ):
            return None
        return window


class _HistorySeed(_HistoryTarget):
    __slots__ = ("token", "count")

    def __init__(self, chat):
        super().__init__(chat)
        self.token = chat._history_seed_token = object()
        self.count = len(chat._message_batch)

    def current(self):
        window = self.window()
        if (
            window is None
            or window.__dict__.get("_history_seed_token") is not self.token
            or len(window._message_batch) != self.count
            or window._has_recent_user_scroll_input()
        ):
            return None
        return window

    def advance(self, remaining, retries=45):
        window = self.current()
        if window is None:
            return
        # 建立历史范围和收到宿主能力握手的顺序不固定。只在主窗口就绪、
        # 首屏提交且闲置时启动，限次等待，换会话或用户输入立即撤销。
        if (
            not window._is_lazy_render_page_active()
            or window._loading_session
            or window._pending_lazy_cards
            or window._is_virtual_recycling
            or window._is_jump_in_flight()
            or not window._is_view_at_bottom()
            or window._history_first_paint_gate().is_waiting
        ):
            if retries:
                # 配额耗尽或交互取消时仍由上面的守卫退出。等候本轮懒队列交回页面。
                delay = 16 if window.chat_container.__dict__.get("_frame_budget") and window._pending_lazy_cards else 64
                QTimer.singleShot(delay, partial(self.advance, remaining, retries - 1))
            return
        batches = window._message_batch
        # 短正文混排时再多准备一个网页，不跨越两个四页脚本组。
        reserve = window.chat_container.__dict__.get("_seed_reserve", 0)
        body = window.chat_container
        bank = bool(
            body.__dict__.get("_session_replay")
            and history_frames_enabled()
            and not window.__dict__.get("_message_search_query")
            and body.devicePixelRatioF().is_integer()
        )
        full = window._rendered_card_count >= min(6 + reserve, window._effective_max_rendered_cards())
        if full and not bank:
            return
        viewport = window._viewport_batch_range()
        if not viewport:
            if retries:
                QTimer.singleShot(32, partial(self.advance, remaining, retries - 1))
            return
        # 单拍至多一张网页，每轮只看相邻的两个槽位。
        start = viewport[0]
        if sys.platform == "win32" and window._rendered_card_count >= 4:
            # 先让邻近的四页完成排版。提前派发下一组会与它们争用像素读回，
            # 造成更远的页面已经可读、轻拖后落到的相邻页却仍是空骨架。
            nearby = window._batch_cards[max(0, start - 8) : viewport[1] + 1]
            if any(cards and not window._batch_fully_rendered(cards) for cards in nearby):
                if retries:
                    QTimer.singleShot(64, partial(self.advance, remaining, retries - 1))
                return
        depth = window._virtual_buffer_batches() + 2 * reserve
        if bank:
            # 最多额外推进八对问答，遇到复杂交互或配额耗尽即停。
            depth += 16
        for idx in range(start - 1, max(-1, start - depth - 1), -1):
            if window._batch_cards[idx] is not None:
                continue
            if len(batches[idx]) != 1 or batches[idx][0].get("role") not in ("assistant", "user"):
                break
            if bank:
                from .history_scene import can_reserve

                slot = window._batch_placeholders.get(idx)
                scene = body.__dict__.get("_session_scene")
                if slot is not None and scene is not None and id(slot) in scene.store.items:
                    continue
                if batches[idx][0].get("role") == "assistant":
                    if not can_reserve(batches[idx][0]) or (scene is not None and scene.prepared >= 8):
                        return
                    if full and not _bank_page(window, viewport, start, depth):
                        if retries:
                            QTimer.singleShot(16, partial(self.advance, remaining, retries - 1))
                        return
            window._expand_history_at(idx)
            ph = window._batch_placeholders.get(idx)
            if ph is None or not window._is_widget_alive(ph):
                break
            anchor = window.chat_layout.indexOf(ph)
            if anchor < 0:
                break
            if reserve and idx > 0:
                # 保留一张独立的估高槽，避免首次滚轮在替换同拍又切开整段历史。
                window._expand_history_at(idx - 1)
                anchor = window.chat_layout.indexOf(ph)
            # 已通过首屏、交互和配额检查。复用正常懒队列，跳过新消息的合并等待。
            window._seeding_history = window.chat_container.__dict__.get("_frame_budget", False)
            try:
                window._restore_pending_placeholder_batches([(idx, anchor)])
            finally:
                window.__dict__.pop("_seeding_history", None)
            webpage = batches[idx][0].get("role") == "assistant"
            remaining -= int(webpage)
            if remaining:
                # 原生用户气泡不占网页名额，同一拍可继续准备相邻的回复。
                delay = 0 if not webpage and body.__dict__.get("_frame_budget") else 16
                QTimer.singleShot(delay, partial(self.advance, remaining, retries))
            break

    # 等真正的画布能力事件，避免在旧宿主和后台会话上轮询。
    def start(self):
        window = self.current()
        if window is None:
            return
        from .history_scene import mixed_rows

        container = window.chat_container
        reserve = 0
        if container.__dict__.get("_scene_replay"):
            reserve = 1 + int(mixed_rows(window._message_batch[-24:]))
        container._seed_reserve = reserve
        extra = 8 if container.__dict__.get("_session_replay") and history_frames_enabled() else 0
        QTimer.singleShot(32, partial(self.advance, 5 + reserve + extra))


def seed_history(chat):
    seed = _HistorySeed(chat)
    body = chat.chat_container
    if body.__dict__.get("_servo_paired_surface"):
        seed.start()
    else:
        body._servo_seed_ready = seed.start


class _HistoryInput(_HistoryTarget):
    __slots__ = ("direction", "motion", "urgent")

    def __init__(self, chat, direction, motion, urgent):
        super().__init__(chat)
        self.direction = direction
        self.motion = motion
        self.urgent = urgent

    def advance(self):
        window = self.window()
        if (
            window is None
            or window.__dict__.get("_history_motion") is not self.motion
            or window._is_virtual_recycling
            or window._is_jump_in_flight()
            or not window._is_lazy_render_page_active()
            or not window._has_recent_user_scroll_input()
        ):
            return
        if window._pending_lazy_cards and not self.urgent:
            # 等真实队列清空后再续取。只有当前输入可以保留一个回调，不轮询、不积压。
            if window.chat_container.__dict__.get("_retained_handoff"):
                window._after_history_drain = self.advance
            return
        restored = window._restore_placeholders_in_viewport(ahead=self.direction)
        # 触控板单次移动超过一屏时，两张短回复可能在同一拍离开视口。
        # 仅在刚刚向前推进、且仍有队列余量时再补一个槽，复用原有页面配额。
        travel = window.__dict__.get("_history_travel")
        if (
            self.urgent
            and restored
            and self.window() is window
            and window.__dict__.get("_history_motion") is self.motion
            and travel
            and travel[-1] > window.chat_scroll_area.viewport().height()
            and len(window._pending_lazy_cards) <= 2
        ):
            window._restore_placeholders_in_viewport(ahead=self.direction)


def _flush_input(owner):
    window = owner()
    if window is not None and (pending := window.__dict__.pop("_pending_history_input", None)):
        pending.advance()


def continue_input(chat, direction, motion, *, fast=False):
    """通常补一张网页，单次跨越整屏时至多补两张。换向、换会话或隐藏时取消。"""
    # 快速同向输入时上一张还在排队。将相邻回复合到这一拍，一起交给懒队列，
    # 避免排空回调还未执行就被下一次输入取消。
    urgent = (
        fast
        and chat.chat_container.__dict__.get("_retained_handoff")
        and motion[1] * direction < 0
        and len(chat._pending_lazy_cards) <= 2
    )
    # 正在连续回放历史快照时，下一次输入可能先于零延时回调。在队列为空时
    # 提前提交邻近的第一张冷页，避免进入视口才开始排版。
    scene = chat.chat_container.__dict__.get("_session_scene")
    replay = (
        not fast
        and scene is not None
        and scene.active
        and scene.prepared
        and not chat._pending_lazy_cards
        and motion[1] * direction < 0
    )
    request = _HistoryInput(chat, direction, motion, urgent)
    if urgent or replay:
        request.advance()
        return
    # 同一轮事件只排一次，后续输入直接替换方向和会话，避免逐个唤醒过期回调。
    queued = "_pending_history_input" in chat.__dict__
    chat._pending_history_input = request
    if not queued:
        QTimer.singleShot(0, partial(_flush_input, request.owner))
