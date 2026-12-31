"""会话换绑后的第一帧及 Qt 延迟销毁后的画面。"""

from threading import Event, get_ident

import pytest
from PyQt5 import sip
from PyQt5.QtCore import QCoreApplication, QEvent

from plugins.qt_frontend.widgets.conversation import message_batches_mixin
from tests.ui.test_history_first_paint import _make_messages, _seed_history

pytestmark = pytest.mark.ui


@pytest.mark.parametrize("deferred", ["0", "1"])
def test_startup_home_survives_agent_initialization(ui_app, qtbot, monkeypatch, deferred):
    """启动绑定默认助手可能在新会话清场前同步装上首页。"""
    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    monkeypatch.setenv("DRIFOX_SWITCH_DEFER_DESTROY", deferred)
    monkeypatch.setattr(chat, "_first_run_enabled", False)
    chat._invalidate_welcome_card()
    monkeypatch.setattr(chat, "_restore_normal_session_context", chat._show_initial_welcome)
    chat._create_new_session(defer_session_start_hook=True)
    home = chat._welcome_footer._card
    assert home is not None
    qtbot.wait(80)
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert not sip.isdeleted(home) and chat._welcome_footer._card is home
    assert chat._welcome_card_cache[chat._window_id] is home
    assert chat.chat_layout.count() == 1 and chat.chat_layout.itemAt(0).widget() is home
    assert home.viewer._icon.isVisible() and home.viewer._icon.width() >= 48
    assert home.viewer._title.isVisible() and home.viewer._title.text()


def test_first_frame_matches_final_draft_and_home_layout(ui_app, qtbot, monkeypatch):
    chat, tm = ui_app["chat_window"], ui_app["tm"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    monkeypatch.setattr(chat, "_first_run_enabled", False)
    monkeypatch.setattr(type(chat), "_WELCOME_STARTUP_MERGE_S", 0)
    monkeypatch.setenv("DRIFOX_FIRST_PAINT_BATCHES", "2")
    chat._create_new_session()
    qtbot.waitUntil(lambda: chat._welcome_footer.showing_home)
    home = chat._welcome_footer._card
    gate = chat._history_first_paint_gate()
    vp = chat.chat_scroll_area.viewport()
    composer = chat._bottom_input_container
    toolbar = chat._bottom_toolbar_strip
    delays = []
    schedule = message_batches_mixin._schedule_lazy_batch

    def track(host, delay):
        if host is chat and gate.is_waiting:
            delays.append(delay)
        schedule(host, delay)

    def geometry():
        return vp.size(), chat._session_bar.geometry(), composer.geometry(), toolbar.geometry()

    monkeypatch.setattr(message_batches_mixin, "_schedule_lazy_batch", track)
    tall = _seed_history(chat, _make_messages(3, False), "frames-tall")
    short = _seed_history(chat, _make_messages(2, False), "frames-short")
    draft = "多行草稿" + "\n下一行" * 7
    monkeypatch.setattr(chat, "_input_draft_texts", {chat._input_draft_key(tall): draft})
    heights = []
    for sid in (tall, short):
        assert tm._bind_session(sid) is chat
        first = geometry()
        heights.append(composer.height())
        qtbot.waitUntil(lambda: not gate.is_waiting and gate._fading is None, timeout=5000)
        assert geometry() == first
    assert heights[0] > heights[1]
    assert delays and 200 not in delays

    assert tm.enter_new_chat() is chat
    assert chat._welcome_footer._card is home and home.viewer._icon.isVisible()
    first, icon = geometry(), home.viewer._icon.geometry()
    qtbot.wait(160)
    assert geometry() == first
    assert home.viewer._icon.isVisible() and home.viewer._icon.geometry() == icon


def test_new_chat_repairs_empty_home_and_cancels_pending_read(ui_app, qtbot, monkeypatch):
    chat, tm = ui_app["chat_window"], ui_app["tm"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    monkeypatch.setattr(chat, "_first_run_enabled", False)
    chat._create_new_session()
    qtbot.waitUntil(lambda: chat._welcome_footer.showing_home)
    sid = chat._current_session_id
    old = chat._welcome_footer._card
    chat.input_area.setPlainText("留在新对话的草稿")
    history = chat.history_manager
    pending = _seed_history(chat, _make_messages(2, False), "frames-pending")
    history.peek_session_record(pending).pop("messages")
    read = history.get_session_by_session_id
    entered, release = Event(), Event()
    main_thread = get_ident()

    def delayed(key, **kwargs):
        if key == pending and get_ident() != main_thread:
            entered.set()
            assert release.wait(10)
        return read(key, **kwargs)

    monkeypatch.setattr(history, "get_session_by_session_id", delayed)
    try:
        chat._load_session_from_record({"session_id": pending})
        qtbot.waitUntil(entered.is_set, timeout=5000)
        chat._clear_chat_area()
        assert chat._welcome_card_cache.get(chat._window_id) is not old
        assert tm.enter_new_chat() is chat
        assert chat._pending_history_load is None
        with qtbot.waitSignal(chat._history_load_ready, timeout=5000):
            release.set()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        assert chat._current_session_id == sid
        assert chat.input_area.toPlainText() == "留在新对话的草稿"
        home = chat._welcome_footer._card
        assert home is not old and home.viewer._icon.isVisible()
    finally:
        release.set()
        chat.input_area.clear()
