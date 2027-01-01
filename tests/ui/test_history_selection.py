"""历史读取失败和仅在内存里的会话切换，使用隔离整窗与合成消息。"""

import pytest

from plugins.qt_frontend.widgets.conversation import history_sessions_mixin as history_ui

pytestmark = pytest.mark.ui


@pytest.mark.parametrize("failure", ["read", "bind", "memory"])
def test_failed_history_selection_keeps_original_chat_and_draft(ui_app, qtbot, monkeypatch, failure):
    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    manager = chat.session_manager
    target = manager.create_new_session()
    current = manager.create_new_session()
    current.add_user_message("正在看的对话")
    chat._display_current_session()
    sid = current.session_id
    target_sid = target.session_id
    assert target_sid in manager.get_session_ids()
    chat.input_area.setPlainText("还没有发送的草稿")
    warnings = []

    def read(history, session_id):
        assert session_id == target_sid
        if failure == "read":
            raise OSError("正文不完整")
        if failure == "bind":
            return {"session_id": session_id, "messages": [{"role": "user", "content": "旧会话"}]}
        return None

    def missing(*args, **kwargs):
        raise LookupError("读取后已删除")

    def denied(*args, **kwargs):
        return False

    monkeypatch.setattr(history_ui, "_read_for_display", read)
    monkeypatch.setattr(chat.backend, "restore_history", missing)
    monkeypatch.setattr(chat.backend, "switch_session", denied)
    monkeypatch.setattr(history_ui.InfoBar, "warning", lambda title, *args, **kwargs: warnings.append(title))
    try:
        assert ui_app["tm"]._bind_session(target_sid) is None
        assert warnings == ["无法打开会话"]
        assert manager.get_current_session().session_id == chat._displayed_session_id == sid
        assert manager.get_current_session().messages[-1]["content"] == "正在看的对话"
        assert chat.input_area.toPlainText() == "还没有发送的草稿"
        qtbot.waitUntil(lambda: not chat._history_first_paint_gate().is_waiting)
        assert any(card.role == "user" for batch in chat._batch_cards if batch for card in batch)
    finally:
        chat.input_area.clear()


def test_in_memory_selection_does_not_reload_unrelated_histories(ui_app, qtbot, monkeypatch):
    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    manager = chat.session_manager
    target = manager.create_new_session()
    chat.backend.edit_session(target, "replace_messages", messages=[{"role": "user", "content": "只在内存中"}])
    current = manager.create_new_session()
    chat._display_current_session()
    assert manager.get_current_session().session_id == current.session_id
    assert target.session_id in manager.get_session_ids()
    reads = []
    original = manager.get_all_sessions

    def track_reads():
        reads.append("sessions")
        return original()

    monkeypatch.setattr(manager, "get_all_sessions", track_reads)
    chat._switch_to_session_by_id(target.session_id)
    assert manager.get_current_session().session_id == chat._displayed_session_id == target.session_id
    assert manager.get_current_session().messages[-1]["content"] == "只在内存中"
    assert reads == []
