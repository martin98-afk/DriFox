"""历史插件的点击、撤销和消息定位，使用完整 Qt 窗口和临时历史库。"""

from threading import Event, get_ident

import pytest

from plugins.qt_frontend.capabilities.history_core import _session_manage
from tests.ui.test_history_first_paint import _make_messages, _reset_to_empty_session, _seed_history

pytestmark = pytest.mark.ui


@pytest.mark.parametrize("cancel", ["current", "new", "replace", "none", "rename", "archive"])
def test_delayed_selection_does_not_take_over(ui_app, qtbot, monkeypatch, cancel):
    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(chat)
    history = chat.history_manager
    original = chat._current_session_id
    draft_key = chat._input_draft_key(original)
    target = _seed_history(chat, _make_messages(120, False), "nav-" + cancel)
    replacement = _seed_history(chat, _make_messages(3, False), "short-" + cancel)
    if cancel != "replace":
        history.peek_session_record(target)["messages"] = []
    main = get_ident()
    read = history.get_session_by_session_id
    calls, jumps = [], []
    entered, release = Event(), Event()

    def delayed(sid, **kwargs):
        if sid == target:
            calls.append(get_ident())
            if calls[-1] != main:
                entered.set()
                assert release.wait(10)
        return read(sid, **kwargs)

    monkeypatch.setattr(history, "get_session_by_session_id", delayed)
    monkeypatch.setattr(chat, "_jump_to_history_message", lambda mid: jumps.append((chat._current_session_id, mid)))
    manage = _session_manage(chat)
    request = manage["request_select"]
    try:
        assert request(target, message_id="first")
        qtbot.waitUntil(entered.is_set)
        pending = chat._pending_history_load
        assert request(target, message_id="hit")
        assert chat._pending_history_load is pending
        assert chat._current_session_id == original
        chat.input_area.setPlainText("保留正在输入的草稿")
        if cancel == "current":
            assert request(original)
        elif cancel == "new":
            chat._create_new_session()
        elif cancel == "replace":
            assert request(replacement)
            qtbot.waitUntil(lambda: chat._current_session_id == replacement)
        elif cancel == "rename":
            history.peek_session_record(target)["title"] = "新的标题"
        elif cancel == "archive":
            monkeypatch.setattr(history, "is_archiving", lambda sid: sid == target)
        expected = chat._current_session_id
        with qtbot.waitSignal(chat._history_load_ready, timeout=8000):
            release.set()
        if cancel == "rename":
            qtbot.waitUntil(lambda: chat._displayed_session_id == target)
            assert chat.session_manager.get_current_session().name == "新的标题"
        assert len(calls) == (2 if cancel == "rename" else 1) and main not in calls
        assert chat._pending_history_load is None
        if cancel in ("none", "rename"):
            assert chat._displayed_session_id == target
            assert len(chat._message_batch) == 240
            assert jumps == [(target, "hit")]
            assert not chat.input_area.toPlainText()
            assert chat._input_draft_texts.get(draft_key) == "保留正在输入的草稿"
        else:
            assert chat._current_session_id == expected != target and not jumps
            if cancel == "current":
                assert chat.input_area.toPlainText() == "保留正在输入的草稿"
    finally:
        release.set()
        chat.input_area.clear()
        chat._input_draft_texts.pop(draft_key, None)
        _reset_to_empty_session(chat)
        for sid in (target, replacement):
            history.delete_history_by_id(sid, missing_ok=True)


@pytest.mark.parametrize("cancel", [True, False])
def test_member_and_context_switch_share_delayed_read(ui_app, qtbot, monkeypatch, cancel):
    chat, tm = ui_app["chat_window"], ui_app["tm"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(chat)
    original = chat._current_session_id
    target = _seed_history(chat, _make_messages(120, False), "member-navigation")
    history = chat.history_manager
    history.peek_session_record(target)["messages"] = []
    read = history.get_session_by_session_id
    main = get_ident()
    calls, opened = [], []
    entered, release = Event(), Event()

    def delayed(sid, **kwargs):
        if sid == target:
            calls.append(get_ident())
            if calls[-1] != main:
                entered.set()
                assert release.wait(10)
        return read(sid, **kwargs)

    monkeypatch.setattr(history, "get_session_by_session_id", delayed)
    monkeypatch.setattr(tm._activity_strip, "session_at", lambda index: target)
    monkeypatch.setattr(tm, "_show_active_history", lambda: opened.append(chat._displayed_session_id))
    try:
        tm._select_team_member(target)
        qtbot.waitUntil(entered.is_set)
        pending = chat._pending_history_load
        tm._on_tab_switch_session_requested(0)
        assert chat._pending_history_load is pending
        assert chat._current_session_id == original and not opened
        if cancel:
            tm._select_team_member(original)
        with qtbot.waitSignal(chat._history_load_ready, timeout=8000):
            release.set()
        assert len(calls) == 1 and main not in calls
        assert opened == ([] if cancel else [target])
        assert chat._current_session_id == (original if cancel else target)
    finally:
        release.set()
        _reset_to_empty_session(chat)
        history.delete_history_by_id(target, missing_ok=True)


def test_sync_select_reuses_restored_history(ui_app, qtbot):
    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(chat)
    target = _seed_history(chat, _make_messages(120, False), "sync-navigation")
    try:
        _session_manage(chat)["select"](target)
        assert chat._displayed_session_id == target
        assert chat._prepared_history.matches(chat.session_manager.get_current_session())
        assert len(chat._message_batch) == 240
    finally:
        _reset_to_empty_session(chat)
        chat.history_manager.delete_history_by_id(target, missing_ok=True)
