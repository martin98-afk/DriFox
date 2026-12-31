"""历史预取在复用窗口、连续输入和隐藏时的调度边界。"""

import gc
from types import SimpleNamespace
from unittest.mock import Mock
from weakref import ref

import pytest
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.widgets import history_prefetch


@pytest.fixture
def prefetch(qtbot, monkeypatch):
    chat = QWidget()
    qtbot.addWidget(chat)
    chat.chat_container = QWidget(chat)
    chat.chat_container._servo_paired_surface = True
    chat.chat_container._retained_handoff = True
    chat._displayed_session_id = "first"
    chat._message_batch = [[{"role": "assistant", "content": "正文"}], [{"role": "user"}]]
    chat._history_drag_full = True
    chat._is_lazy_render_page_active = lambda: not chat.__dict__.get("_chat_page_hidden")
    chat._is_view_at_bottom = lambda: True
    chat._has_recent_user_scroll_input = chat._is_jump_in_flight = lambda: False
    chat._loading_session = chat._is_virtual_recycling = False
    chat._pending_lazy_cards = []
    chat._history_first_paint_gate = lambda: SimpleNamespace(is_waiting=False)
    chat._effective_max_rendered_cards = lambda: 10
    chat._rendered_card_count = 1
    chat._batch_cards = [None, [object()]]
    chat._viewport_batch_range = lambda: (1, 1)
    chat._virtual_buffer_batches = lambda: 8
    chat._expand_history_at = Mock()
    chat._is_widget_alive = lambda slot: True
    chat._batch_placeholders = {0: object()}
    chat.chat_layout = SimpleNamespace(indexOf=lambda slot: 0)
    chat._restore_pending_placeholder_batches = Mock()
    chat._restore_placeholders_in_viewport = Mock()
    pending = []
    monkeypatch.setattr(history_prefetch, "QTimer", SimpleNamespace(singleShot=lambda ms, cb: pending.append((ms, cb))))
    return chat, pending


@pytest.mark.parametrize("reason", ["hidden", "destroyed", "other_session", "new_seed", "loading", "current"])
def test_seed_rechecks_session_and_visibility_before_retry(prefetch, reason):
    chat, pending = prefetch
    history_prefetch.seed_history(chat)
    if reason == "hidden":
        chat._chat_page_hidden = True
    elif reason == "destroyed":
        chat._is_destroyed = True
    elif reason == "other_session":
        # 驻留会话恢复后可沿用同一容器和相等的批次数。
        chat._displayed_session_id = "second"
        chat._message_batch = [[{"role": "assistant", "content": "新正文"}], [{"role": "user"}]]
    elif reason == "new_seed":
        history_prefetch.seed_history(chat)
    elif reason == "loading":
        chat._loading_session = True
    pending.pop(0)[1]()
    if reason in ("loading", "new_seed"):
        chat._expand_history_at.assert_not_called()
        assert len(pending) == 1
        chat._loading_session = False
        pending.pop()[1]()
    if reason in ("loading", "new_seed", "current"):
        chat._restore_pending_placeholder_batches.assert_called_once_with([(0, 0)])
    else:
        chat._expand_history_at.assert_not_called()
        assert not pending


def test_late_canvas_notification_does_not_change_reserve_on_reused_window(prefetch):
    chat, pending = prefetch
    body = chat.chat_container
    body._servo_paired_surface = False
    history_prefetch.seed_history(chat)
    assert not pending
    chat._displayed_session_id = "second"
    body._seed_reserve = 2
    body.__dict__.pop("_servo_seed_ready")()
    assert body._seed_reserve == 2
    assert not pending


@pytest.mark.parametrize("switch", ["before_timer", "before_drain", "none"])
def test_input_rechecks_session_in_shared_container(prefetch, switch):
    chat, pending = prefetch
    chat._has_recent_user_scroll_input = lambda: True
    chat._pending_lazy_cards.append(object())
    chat._history_motion = (1, 1000)
    history_prefetch.continue_input(chat, -1, chat._history_motion)
    if switch == "before_timer":
        chat._displayed_session_id = "second"
    pending.pop()[1]()
    if switch == "before_timer":
        assert "_after_history_drain" not in chat.__dict__
        return
    chat._pending_lazy_cards.clear()
    if switch == "before_drain":
        chat._displayed_session_id = "second"
    chat.__dict__.pop("_after_history_drain")()
    if switch == "none":
        chat._restore_placeholders_in_viewport.assert_called_once_with(ahead=-1)
    else:
        chat._restore_placeholders_in_viewport.assert_not_called()


def test_input_burst_schedules_only_latest_direction(prefetch):
    chat, pending = prefetch
    chat._has_recent_user_scroll_input = lambda: True
    for step in range(100):
        direction = 1 if step == 99 else -1
        chat._history_motion = (step, -direction * 500)
        history_prefetch.continue_input(chat, direction, chat._history_motion)
    assert len(pending) == 1
    pending.pop()[1]()
    chat._restore_placeholders_in_viewport.assert_called_once_with(ahead=1)
    chat._history_motion = (100, 500)
    history_prefetch.continue_input(chat, -1, chat._history_motion)
    assert len(pending) == 1
    pending.pop()[1]()
    assert chat._restore_placeholders_in_viewport.call_count == 2
    chat._restore_placeholders_in_viewport.assert_called_with(ahead=-1)


def test_user_bubble_continuation_does_not_restore_reused_session(prefetch):
    chat, pending = prefetch
    chat._message_batch[0][0]["role"] = "user"
    chat.chat_container._frame_budget = True
    history_prefetch.seed_history(chat)
    pending.pop()[1]()
    assert len(pending) == 1 and pending[0][0] == 0
    chat._displayed_session_id = "second"
    pending.pop()[1]()
    chat._restore_pending_placeholder_batches.assert_called_once_with([(0, 0)])
    assert not pending


def test_frame_quota_retry_stops_when_hidden(prefetch, monkeypatch):
    chat, pending = prefetch
    monkeypatch.setattr(history_prefetch, "history_frames_enabled", lambda: True)
    monkeypatch.setattr(history_prefetch, "sys", SimpleNamespace(platform="darwin"))
    bank = Mock(return_value=False)
    monkeypatch.setattr(history_prefetch, "_bank_page", bank)
    chat.chat_container._session_replay = True
    monkeypatch.setattr(chat.chat_container, "devicePixelRatioF", lambda: 1.0)
    chat._rendered_card_count = 6
    history_prefetch.seed_history(chat)
    pending.pop()[1]()
    assert len(pending) == 1 and pending[0][0] == 16
    chat._chat_page_hidden = True
    pending.pop()[1]()
    bank.assert_called_once()
    assert not pending


def test_finished_input_releases_gesture_without_cyclic_gc(prefetch):
    class Motion:
        pass

    chat, pending = prefetch
    chat._has_recent_user_scroll_input = lambda: True
    chat._history_motion = Motion()
    gesture = ref(chat._history_motion)
    enabled = gc.isenabled()
    gc.disable()
    try:
        history_prefetch.continue_input(chat, -1, chat._history_motion)
        pending.pop()[1]()
        del chat._history_motion
        assert gesture() is None
    finally:
        if enabled:
            gc.enable()


def test_fast_input_rechecks_session_after_first_restore(prefetch):
    chat, pending = prefetch
    chat._has_recent_user_scroll_input = lambda: True
    chat._history_motion = (1, 20000)
    chat._history_travel = (800,)
    chat.chat_scroll_area = SimpleNamespace(viewport=lambda: SimpleNamespace(height=lambda: 400))

    def restore(*, ahead):
        chat._displayed_session_id = "second"
        return 1

    chat._restore_placeholders_in_viewport.side_effect = restore
    history_prefetch.continue_input(chat, -1, chat._history_motion, fast=True)
    chat._restore_placeholders_in_viewport.assert_called_once_with(ahead=-1)
    assert not pending
