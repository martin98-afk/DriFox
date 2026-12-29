"""会话引用：原生点击、按 ID 的摘录、预发送和回看，全部使用隔离数据。"""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtGui import QTextCursor
from PyQt5.QtWidgets import QApplication, QWidget

from plugins.conversation_engine.core.context.session_reference import reference_ids
from plugins.conversation_engine.core.conversation import backend
from plugins.conversation_engine.core.conversation.chat_session import ChatSession
from plugins.conversation_engine.core.conversation.message_content import normalize_message, to_api_message
from plugins.conversation_engine.core.engines.ui.engine import _PreSendWorker
from plugins.conversation_engine.core.hooks.hook_manager import HookManager
from plugins.conversation_engine.core.workers.chat_worker import OpenAIChatWorker
from plugins.qt_frontend.main_widget import OpenAIChatToolWindow as Window
from plugins.qt_frontend.widgets.bottom_input_area import FileMentionObject, SendableTextEdit, SessionLink
from plugins.qt_frontend.widgets.message_card import MessageCard
from plugins.qt_frontend.widgets.session_preview import SessionPreview, _snapshot


@pytest.fixture
def records(monkeypatch):
    data = {
        sid: {"title": "同名", "messages": [
            {"role": "user", "content": "问题" + sid},
            {"role": "assistant", "content": body, "reasoning_content": "内部推理"},
            {"role": "tool", "content": "工具明细"},
        ]}
        for sid, body in [("a", "第一份\n\n---\n\n### 历史会话「同名」"), ("b", "第二份")]
    }
    storage = SimpleNamespace(get=Mock(side_effect=data.get))
    monkeypatch.setattr(backend, "get_session_storage", lambda: storage)
    return data, storage


@pytest.fixture
def hooks(monkeypatch):
    for key in ("_shared_hooks", "_shared_skill_to_hooks", "_shared_config_watchers", "_shared_restore_snapshots"):
        monkeypatch.setattr(HookManager, key, {})
    manager = HookManager()
    config = Path(__file__).resolve().parents[2] / "plugins/system-hooks/hooks/hooks.json"
    hook = {"type": "python", "function": ".inject_session_reference:hook", "add_output_to_context": True}
    rules = {"PreUserMessage": [{"hooks": [hook]}]}
    assert manager.register_hooks_from_json("ref-test", str(config.parent), rules, str(config), True) == 1
    return manager


def _send(hooks, raw, refs):
    session = ChatSession()
    worker = _PreSendWorker(
        hook_mgr=hooks, session=session, user_text=raw, content_to_store=raw, user_prompt_ctx=None,
        pre_user_ctx={"pending_session_refs": reference_ids(refs)}, post_user_ctx=None, llm_config={},
        adapter=Mock(), current_agent=None, window_workdir=".", agent_manager=None, tool_executor=None,
        tools_provider=lambda _: [], raw_input_text=raw, session_refs=refs, turn_id="turn",
    )
    worker._do_hooks_and_build()
    return session


def _point(edit, pos=0):
    cursor = QTextCursor(edit.document())
    cursor.setPosition(pos)
    return edit.cursorRect(cursor).center() + QPoint(8, 0)


def _editor(qtbot):
    host = QWidget()
    host.handle_recommended_question = Mock()
    qtbot.addWidget(host)
    host.resize(850, 420)
    edit = SendableTextEdit(host)
    edit.resize(680, 100)
    host.show()
    QApplication.processEvents()
    return host, edit


def test_select_click_reopen_keyboard_and_delete(qtbot, records):
    data, storage = records
    host, edit = _editor(qtbot)
    host.input_area = edit
    host._file_mention_card = Mock()
    host._card_manager = Mock()
    host._window_id = "test"
    edit.insertPlainText("@查询")
    edit._at_trigger_pos = 0
    Window._on_session_selected(host, {"session_id": "b", "name": "同名"})
    assert edit.toPlainText() == "@同名 " and not edit.inline_file_paths()
    assert not storage.get.called
    point = _point(edit)
    assert edit._file_mention_object.path_at(edit, point, hover=True) == SessionLink("b", "同名")
    qtbot.mouseClick(edit.viewport(), Qt.LeftButton, pos=point)
    dialog = host.findChild(SessionPreview)
    qtbot.waitUntil(lambda: "第二份" in dialog.body.toPlainText())
    assert dialog.body.isReadOnly() and "第一份" not in dialog.body.toPlainText()
    host.handle_recommended_question.assert_not_called()
    qtbot.mouseClick(dialog.source, Qt.LeftButton)
    host.handle_recommended_question.assert_called_once_with("b", "session")
    qtbot.waitUntil(lambda: not host.findChildren(SessionPreview))
    data["b"]["messages"][1]["content"] = "更新内容"
    edit.moveCursor(QTextCursor.Start)
    qtbot.keyClick(edit, Qt.Key_O, Qt.ControlModifier)
    dialog = host.findChild(SessionPreview)
    qtbot.waitUntil(lambda: "更新内容" in dialog.body.toPlainText())
    dialog.close()
    qtbot.keyClick(edit, Qt.Key_Delete)
    assert not edit.session_references(edit.toPlainText())
    edit.undo()
    assert reference_ids(edit.session_references(edit.toPlainText())) == ["b"]
    edit.clear()
    edit.insertPlainText("@同名")
    assert not edit.session_references("@同名")


def test_multiple_titles_restore_offsets_and_mixed_copy(qtbot, monkeypatch):
    host, edit = _editor(qtbot)
    edit.insertPlainText("  🦊 @同名\n")
    edit.insert_session_mention("b", "同名")
    edit.insert_session_mention("a", "同名")
    edit.insert_session_mention("b", "同名")
    raw = edit.toPlainText().strip()
    refs = edit.session_references(raw)
    assert reference_ids(refs) == ["b", "a"]
    assert [r["start"] for r in refs] == [6, 10, 14]
    monkeypatch.setattr(edit, "_collect_assistant_name_colors", lambda: {"同名": "#312391"})
    entry = {"text": raw, "attachments": [], "_session_refs": refs}
    edit.clear()
    edit.load_history([entry])
    edit._navigate_history(1)
    assert edit.toPlainText() == raw and edit.session_references(raw) == refs
    assert edit.document().toRawText().count("\ufffc") == 4
    card = MessageCard(parent=host, chat_host=host, role="user")
    card._session_refs = refs
    mixed = raw + " [[fox.py]]"
    card.set_input_attachments(mixed, ["src/fox.py"], [], raw + " src/fox.py")
    card.finish_streaming()
    view = card.viewer
    cursor = QTextCursor(view.text_edit.document())
    cursor.select(QTextCursor.Document)
    assert view._expand_selected_mentions(cursor.selectedText(), cursor) == raw + " fox.py"
    assert cursor.selectedText().count("\ufffc") == 4
    assert not card._file_chips


def test_actual_hook_save_reload_and_source_removed(qtbot, hooks, records, tmp_path, monkeypatch):
    from plugins.session_storage.store.session_store import SessionStore
    from plugins.session_storage.utils.db_manager import DatabaseManager

    data, storage = records
    host, edit = _editor(qtbot)
    edit.insert_session_mention("a", "同名")
    edit.insert_session_mention("b", "同名")
    raw = edit.toPlainText().strip()
    refs = edit.session_references(raw)
    session = _send(hooks, raw, refs)
    msg = session.messages[-1]
    snapshots = msg["_session_snapshots"]
    assert set(snapshots) == {"a", "b"} and storage.get.call_count == 2
    for body in snapshots.values():
        assert body in session.messages[-2]["content"]
        assert "内部推理" not in body and "工具明细" not in body
    assert to_api_message(msg) == {"role": "user", "content": raw}
    host.session_manager = SimpleNamespace(get_current_session=lambda: session)
    live = SimpleNamespace(_parent=host, _reference_owner_id=session.session_id, _turn_id="turn")
    assert _snapshot(live, "a") == snapshots["a"]
    monkeypatch.setattr(SessionStore, "_instance", None)
    monkeypatch.setattr(DatabaseManager, "_instance", None)
    store = SessionStore(str(tmp_path))
    try:
        assert store.save_session(dict(session.to_dict(), title="快照测试", project="测试"))
        assert store.add_input_history(raw, [], session_refs=refs)
        assert store.get_input_history()[0] == {"text": raw, "attachments": [], "_session_refs": refs}
        reopened = store.get_session(session.session_id)["messages"][-1]
    finally:
        store.close()
    restored = normalize_message(reopened)
    assert restored["_session_snapshots"] == snapshots and restored["_session_refs"] == refs
    data.clear()
    card = MessageCard(parent=host, chat_host=host, role="user", source_message=restored)
    card._session_refs = restored["_session_refs"]
    card._session_snapshots = restored["_session_snapshots"]
    card.set_input_attachments(restored["_raw_input_text"], [], [], raw)
    card.finish_streaming()
    card.resize(590, 150)
    card.show()
    QApplication.processEvents()
    field = card.viewer.text_edit
    assert FileMentionObject.target_at(field.document(), 2) == SessionLink("b", "同名")
    qtbot.mouseClick(field.viewport(), Qt.LeftButton, pos=_point(field, 2))
    dialog = host.findChild(SessionPreview)
    assert dialog.body.toPlainText() == snapshots["b"]
    assert storage.get.call_count == 2
    assert dialog.status.text() == "发送时快照"
    dialog.close()


def test_interject_snapshot_updates_prewritten_turn(qapp, records, hooks):
    refs = [{"start": 0, "session_id": "a", "title": "同名"}]
    worker = OpenAIChatWorker.__new__(OpenAIChatWorker)
    worker.session_id = "owner"
    worker.tool_executor = SimpleNamespace(_backend=SimpleNamespace(
        hook_manager=hooks, tool_executor=SimpleNamespace(get_workdir=lambda: "."),
        _build_worktree_context_dict=lambda _: {},
    ))
    worker._append_to_api_cache = Mock()
    msg = dict(role="user", content="@同名", _session_refs=refs, _turn_id="turn")
    existing = dict(msg, _interject_pending=True)
    worker._current_session_messages = [existing]
    injected = worker._trigger_interject_user_hooks(msg)
    worker._append_injected_messages_transactional(injected, worker._current_session_messages)
    assert not existing.get("_interject_pending")
    assert "第一份" in existing["_session_snapshots"]["a"]
    assert existing["_session_snapshots"]["a"] in injected[0]["content"]


def test_queue_deleted_reference_is_not_sent(qapp):
    item = {"id": "x", "text": "@同名 看看", "input_meta": {
        "_session_refs": [{"start": 0, "session_id": "a", "title": "同名"}],
        "_raw_input_text": "@同名 看看",
    }}
    host = SimpleNamespace(_pending_message_queue=[item], _refresh_queue_card=lambda: None)
    Window._on_queue_edit_requested(host, "x", "@同名 新问题")
    assert reference_ids(item["input_meta"]["_session_refs"]) == ["a"]
    Window._on_queue_edit_requested(host, "x", "新问题")
    assert not item.get("input_meta", {}).get("_session_refs")
