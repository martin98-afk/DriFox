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
