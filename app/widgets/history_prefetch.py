"""首屏落定后，用空闲配额准备历史方向的第一组真实页面。"""

from weakref import ref

from PyQt5 import sip
from PyQt5.QtCore import QTimer


def seed_history(chat):
    owner = ref(chat)
    token = chat._history_seed_token = object()
    count = len(chat._message_batch)
    owner_body = ref(chat.chat_container)

    def advance(remaining, retries=45):
        window = owner()
        if (
            window is None
            or sip.isdeleted(window)
            or window.__dict__.get("_history_seed_token") is not token
            or len(window._message_batch) != count
            or not window._history_drag_full
            or window.chat_container is not owner_body()
            or window._has_recent_user_scroll_input()
            or window.__dict__.get("_thumb_dragging")
        ):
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
                QTimer.singleShot(delay, lambda: advance(remaining, retries - 1))
            return
        batches = window._message_batch
        # 短正文混排时再多准备一个网页，不跨越两个四页脚本组。
        reserve = window.chat_container.__dict__.get("_seed_reserve", 0)
        if window._rendered_card_count >= min(6 + reserve, window._effective_max_rendered_cards()):
            return
        viewport = window._viewport_batch_range()
        if not viewport:
            if retries:
                QTimer.singleShot(32, lambda: advance(remaining, retries - 1))
            return
        # 单拍至多一张网页，每轮只看相邻的两个槽位。
        start = viewport[0]
        depth = window._virtual_buffer_batches() + 2 * reserve
        for idx in range(start - 1, max(-1, start - depth - 1), -1):
            if window._batch_cards[idx] is not None:
                continue
            if len(batches[idx]) != 1 or batches[idx][0].get("role") not in ("assistant", "user"):
                break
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
                if not webpage and window.chat_container.__dict__.get("_frame_budget"):
                    QTimer.singleShot(0, lambda: advance(remaining, retries))
                else:
                    QTimer.singleShot(16, lambda: advance(remaining, retries))
            break

    # 等真正的画布能力事件，避免在旧宿主和后台会话上轮询。
    def start():
        window, container = owner(), owner_body()
        if window is None or container is None or window.__dict__.get("_history_seed_token") is not token:
            return
        from app.widgets.history_scene import mixed_rows

        reserve = 0
        if container.__dict__.get("_scene_replay"):
            reserve = 1 + int(mixed_rows(window._message_batch[-24:]))
        container._seed_reserve = reserve
        QTimer.singleShot(32, lambda: advance(5 + reserve))

    body = chat.chat_container
    if body.__dict__.get("_servo_paired_surface"):
        start()
    else:
        body._servo_seed_ready = start


def continue_input(chat, direction, motion):
    """每次输入最多补一张网页。新输入、换向、换会话或隐藏都会取消。"""
    owner = ref(chat)
    body = ref(chat.chat_container)

    def advance():
        window = owner()
        if (
            window is None
            or sip.isdeleted(window)
            or window.__dict__.get("_history_motion") is not motion
            or window.chat_container is not body()
            or window._is_virtual_recycling
            or not window._history_drag_full
            or window._is_jump_in_flight()
            or window.__dict__.get("_thumb_dragging")
            or not window._is_lazy_render_page_active()
            or not window._has_recent_user_scroll_input()
        ):
            return
        if window._pending_lazy_cards:
            # 等真实队列清空后再续取。只有当前输入可以保留一个回调，不轮询、不积压。
            if window.chat_container.__dict__.get("_retained_handoff"):
                window._after_history_drain = advance
            return
        window._restore_placeholders_in_viewport(ahead=direction)

    QTimer.singleShot(0, advance)
