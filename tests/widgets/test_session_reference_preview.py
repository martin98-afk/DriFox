"""会话引用：原生点击、按 ID 的摘录、预发送和回看，全部使用隔离数据。"""

from importlib import import_module
from pathlib import Path
from threading import Event, current_thread, main_thread
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt5 import sip
from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtGui import QTextCursor
from PyQt5.QtWidgets import QApplication, QDialog, QMessageBox, QWidget

from plugins.context_pipeline.core.context.session_reference import reference_ids
from plugins.session_backend.core.conversation import backend
from plugins.session_backend.core.conversation.chat_session import ChatSession
from plugins.session_backend.core.conversation.message_content import normalize_message, to_api_message
from plugins.session_backend.core.engines.ui.engine import InputPreparation
from plugins.hook_dispatch.core.hooks.hook_manager import HookManager
from plugins.model_backend.inference.model_exchange import ModelExchange
from plugins.qt_frontend.main_widget import OpenAIChatToolWindow as Window
from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry, WorkbenchTabInfo
from plugins.qt_frontend.widgets.bottom_input_area import FileMentionObject, SendableTextEdit, SessionLink
from plugins.qt_frontend.widgets.message_card import MessageCard
from plugins.qt_frontend.widgets.session_preview import _snapshot, show_reference
from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow
from plugins.qt_frontend.widgets.workbench_panel import WorkbenchPanel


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
    worker = InputPreparation(
        hook_mgr=hooks, session=session, user_text=raw, content_to_store=raw, user_prompt_ctx=None,
        pre_user_ctx={"pending_session_refs": reference_ids(refs)}, post_user_ctx=None, llm_config={},
        adapter=Mock(), current_agent=None, window_workdir=".", agent_manager=None, tool_resources=None,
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


def _workbench(host, monkeypatch):
    host.resize(1200, 500)
    panel = WorkbenchPanel(host)
    panel.setGeometry(700, 0, 500, 500)
    panel.show()
    ui = import_module("plugins.file-tree.ui")
    from drifox_zero.capabilities.bootstrap import ensure_registered
    from drifox_zero.capabilities.registry import CapabilityRegistry

    ensure_registered("ui")
    capabilities = CapabilityRegistry.get_instance()
    pool = capabilities.build_pool(surface="ui", plugin="file-tree", host=host, declared={"document.preview.register"})
    release = pool["document.preview.register"](ui._document_receiver())
    host.destroyed.connect(lambda: release())
    info = WorkbenchTabInfo("file-tree", "file-tree", "文件树", ui._create_page)
    registry = UIPluginRegistry.get_instance()
    monkeypatch.setattr(registry, "get_workbench_tabs", lambda: [info])
    manager = SimpleNamespace(workbench_panel=panel, open_workbench_tab=panel.open_plugin_page, get_current_window=lambda: host)
    monkeypatch.setattr(TabManagerWindow, "get_instance", lambda: manager)
    return panel


def test_select_click_reopen_keyboard_and_delete(qtbot, records, monkeypatch):
    data, storage = records
    host, edit = _editor(qtbot)
    panel = _workbench(host, monkeypatch)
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
    assert not host.findChildren(QDialog, "sessionReferencePreview")
    tree = panel.get_plugin_page("file-tree")
    page = tree._preview_page
    body = page._md_view
    qtbot.waitUntil(lambda: "第二份" in body.toPlainText())
    assert panel.current_tab_id() == "file-tree" and tree._stack.currentWidget() is page
    assert body.isReadOnly() and "第一份" not in body.toPlainText()
    assert page._name_label.full_text() == "同名" and page._readonly_status.text() == "当前摘录"
    assert not page.current_path() and not page._enter_edit() and not page.save_current()
    assert all(w.isHidden() for w in (page._edit_btn, page._save_btn, page._reload_btn, page._open_with_btn))
    host.handle_recommended_question.assert_not_called()
    qtbot.mouseClick(page._source_btn, Qt.LeftButton)
    host.handle_recommended_question.assert_called_once_with("b", "session")
    data["b"]["messages"][1]["content"] = "更新内容"
    edit.moveCursor(QTextCursor.Start)
    qtbot.keyClick(edit, Qt.Key_O, Qt.ControlModifier)
    qtbot.waitUntil(lambda: "更新内容" in body.toPlainText())
    assert tree._preview_page is page
    qtbot.mouseClick(page._back_btn, Qt.LeftButton)
    assert tree._stack.currentWidget() is not page and not body.toPlainText()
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
    from plugins.storage_backend.store.session_store import SessionStore
    from plugins.storage_backend.utils.db_manager import DatabaseManager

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
    panel = _workbench(host, monkeypatch)
    field = card.viewer.text_edit
    assert FileMentionObject.target_at(field.document(), 2) == SessionLink("b", "同名")
    qtbot.mouseClick(field.viewport(), Qt.LeftButton, pos=_point(field, 2))
    tree = panel.get_plugin_page("file-tree")
    page = tree._preview_page
    assert page._md_view.toPlainText() == snapshots["b"]
    assert storage.get.call_count == 2
    assert page._readonly_status.text() == "发送时快照"
    panel.open_start_tab()
    panel.open_plugin_page("file-tree")
    tree._on_refresh()
    qtbot.waitUntil(page._md_view.isVisible)
    assert page._md_view.toPlainText() == snapshots["b"] and storage.get.call_count == 2
    assert not host.handle_recommended_question.called
    qtbot.mouseClick(page._source_btn, Qt.LeftButton)
    host.handle_recommended_question.assert_called_once_with("b", "session")


def test_readonly_search_and_switch_back_to_file(qtbot, monkeypatch, tmp_path, records):
    data, storage = records
    host, edit = _editor(qtbot)
    panel = _workbench(host, monkeypatch)
    tree = UIPluginRegistry.get_instance().open_workbench_page("file-tree")
    path = tmp_path / "sample.txt"
    path.write_bytes(b"original text")
    assert tree.preview_path(str(path))
    page = tree._preview_page
    assert page._enter_edit()
    page._code_view.insertPlainText("draft")
    page.prompt_unsaved = Mock(return_value=QMessageBox.Cancel)
    link = SessionLink("b", "<b>标题</b>")
    show_reference(edit, link)
    page.prompt_unsaved.assert_called_once()
    assert not storage.get.called and page.has_unsaved_changes()
    assert "draft" in page._code_view.toPlainText()
    page.prompt_unsaved.return_value = QMessageBox.No
    data["b"]["messages"][1]["content"] = "🦊 <img src='no.png'> [链接](file:///a) " + "关键词 " * 160
    show_reference(edit, link)
    body = page._md_view
    qtbot.waitUntil(lambda: "关键词" in body.toPlainText())
    assert "<img src='no.png'>" in body.toPlainText() and page._name_label.textFormat() == Qt.PlainText
    assert panel.get_plugin_page("file-tree")._preview_page is page
    assert page.current_kind() == "readonly" and not page.has_unsaved_changes()
    body.setFocus()
    qtbot.keyClick(body, Qt.Key_F, Qt.ControlModifier)
    assert page._find_bar.isVisible()
    page._find_bar._edit.setText("关键词")
    assert len(page._find_ranges) == 160 and len(body.extraSelections()) == 160
    assert body.textCursor().selectedText() == "关键词" and body.isVisible()
    qtbot.keyClick(page._find_bar._edit, Qt.Key_Return)
    assert page._find_index == 1
    qtbot.keyClick(page._find_bar._edit, Qt.Key_Escape)
    assert page._find_bar.isHidden() and not body.extraSelections()
    old = body.document()
    assert tree.preview_path(str(path))
    qtbot.waitUntil(lambda: sip.isdeleted(old))
    assert tree._preview_page is page and page.current_path() == str(path)
    assert page._code_view.toPlainText() == "original text" and path.read_bytes() == b"original text"
    assert page._source_btn.isHidden() and page._readonly_status.isHidden()
    assert page._open_with_btn.isVisible() and page._reload_btn.isVisible() and page._edit_btn.isVisible()
    assert page._enter_edit()


def test_late_excerpt_cannot_replace_next_preview(qtbot, monkeypatch, tmp_path):
    from drifox_zero import sdk

    host, edit = _editor(qtbot)
    panel = _workbench(host, monkeypatch)
    release = Event()
    started = Event()
    readers = []

    def read(ids):
        if ids == ["a"]:
            readers.append(current_thread())
            started.set()
            release.wait(5)
        return SimpleNamespace(snapshots={"a": "迟到的结果", "b": "新的内容"})

    monkeypatch.setattr(sdk, "build_referenced_context", read)
    for next_is_file in (False, True):
        release.clear()
        started.clear()
        try:
            show_reference(edit, SessionLink("a", "同名"))
            qtbot.waitUntil(started.is_set)
            assert readers[-1] is not main_thread()
            tree = panel.get_plugin_page("file-tree")
            page = tree._preview_page
            old = page._md_view.document()
            if next_is_file:
                path = tmp_path / "next.txt"
                path.write_bytes(b"next")
                assert tree.preview_path(str(path))
            else:
                show_reference(edit, SessionLink("b", "同名"))
                qtbot.waitUntil(lambda: page._md_view.toPlainText() == "新的内容")
            qtbot.waitUntil(lambda: sip.isdeleted(old))
        finally:
            release.set()
        qtbot.waitUntil(lambda: not readers[-1].is_alive())
        if next_is_file:
            assert page._code_view.toPlainText() == "next" and not page._md_view.toPlainText()
        else:
            assert page._md_view.toPlainText() == "新的内容"
            page._source_btn.click()
            host.handle_recommended_question.assert_called_once_with("b", "session")


def test_pending_snapshot_and_missing_snapshot_never_read_current(qtbot, monkeypatch, records):
    _, storage = records
    host, _ = _editor(qtbot)
    panel = _workbench(host, monkeypatch)
    card = QWidget(host)
    card.role, card._session_refs, card._parent = "user", [], host
    card._turn_id, card._reference_owner_id = "turn", "owner"
    field = QWidget(card)
    session = SimpleNamespace(session_id="owner", messages=[])
    host.session_manager = SimpleNamespace(get_current_session=lambda: session)
    link = SessionLink("b", "同名")
    show_reference(field, link)
    page = panel.get_plugin_page("file-tree")._preview_page
    assert "等待" in page._md_view.toPlainText()
    page.open_find()
    page._find_bar._edit.setText("快照")
    session.messages.append({"role": "user", "_turn_id": "turn", "_session_snapshots": {"b": "已写入快照"}})
    qtbot.waitUntil(lambda: page._md_view.toPlainText() == "已写入快照")
    assert page._md_view.textCursor().selectedText() == "快照"
    session.session_id = "other"
    show_reference(field, link)
    assert "没有可用" in page._md_view.toPlainText() and not storage.get.called


def test_missing_preview_plugin_is_not_a_dialog_or_a_read(qtbot, monkeypatch, records):
    from plugins.qt_frontend.qt.info_bar import InfoBar

    host, edit = _editor(qtbot)
    _, storage = records
    warning = Mock()
    monkeypatch.setattr(InfoBar, "warning", warning)
    monkeypatch.setattr(UIPluginRegistry.get_instance(), "open_workbench_page", Mock(return_value=QWidget(host)))
    show_reference(edit, SessionLink("a", "同名"))
    warning.assert_called_once()
    assert not storage.get.called and not host.findChildren(QDialog, "sessionReferencePreview")


def test_interject_snapshot_updates_prewritten_turn(qapp, records, hooks):
    refs = [{"start": 0, "session_id": "a", "title": "同名"}]
    worker = ModelExchange.__new__(ModelExchange)
    worker.session_id = "owner"
    worker.tool_resources = SimpleNamespace(_backend=SimpleNamespace(
        hook_manager=hooks, tool_resources=SimpleNamespace(get_workdir=lambda: "."),
        _build_worktree_context_dict=lambda _: {},
    ))
    worker._append_to_api_cache = Mock()
    msg = dict(role="user", content="@同名", _session_refs=refs, _turn_id="turn")
    existing = dict(msg, _interject_pending=True)
    worker._current_session_messages = [existing]
    from plugins.hook_dispatch.conversation_hooks import interject
    injected = interject(msg, worker.tool_resources, worker.session_id)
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
