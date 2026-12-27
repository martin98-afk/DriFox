"""连续切页时，旧会话排队中的懒渲染不能再唤醒当前页面。"""

import pytest

from tests.ui.test_history_first_paint import _make_messages, _seed_history


@pytest.mark.ui
def test_rapid_switch_only_drains_last_queue(ui_app, qtbot, monkeypatch):
    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    ids = [_seed_history(chat, _make_messages(1, False), f"quick-{n}") for n in range(6)]
    calls = []
    extend = chat._extend_jump_scroll_lock

    def observe():
        calls.append((chat._displayed_session_id, len(chat._pending_lazy_cards)))
        extend()

    monkeypatch.setattr(chat, "_extend_jump_scroll_lock", observe)
    for sid in ids:
        chat._switch_to_session_by_id(sid)
        assert chat._displayed_session_id == sid
        assert chat._pending_lazy_cards
    calls.clear()
    qtbot.waitUntil(lambda: not chat._loading_session and not chat._pending_lazy_cards, timeout=8000)
    qtbot.wait(80)
    assert calls and all(sid == ids[-1] and pending > 0 for sid, pending in calls), calls
    assert not chat._lazy_batch_timer_active
    assert chat._batch_cards[1][0]._lazy_rendered


@pytest.mark.ui
def test_switch_to_question_only_finishes_without_old_timer(ui_app, qtbot):
    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    first = _seed_history(chat, _make_messages(1, False), "before-question")
    last = _seed_history(chat, _make_messages(1, False)[:1], "only-question")
    chat._switch_to_session_by_id(first)
    assert chat._pending_lazy_cards
    chat._switch_to_session_by_id(last)
    qtbot.wait(80)
    assert chat._displayed_session_id == last
    assert not chat._pending_lazy_cards and not chat._lazy_batch_timer_active
    assert not chat._loading_session
    assert chat._batch_cards[0][0].role == "user"
