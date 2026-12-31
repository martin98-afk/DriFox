"""回归测试：流式撤销至空会话后，old worker finalize 不得复活已撤销消息

症状（P052）：用户消息卡片撤销后 UI 已消失，但消息仍留在消息列表（重进会话可见）。

根因（H1，已证实）：
1. 流式中用户点「撤销到这里」撤销第一轮（round 0）→ session 截断至空
2. `_persist_session_after_mutation` 空会话分支早退 → 不设置 _truncation_sentinel
3. old worker 的 finalize 完成 → `_on_finalize_complete` / `_apply_interrupted_messages_to_session`
   无哨兵拦截 → 用 worker 的完整旧快照覆写空会话 → 消息复活 + save+flush 落盘

修复：
- F1: `_undo_from_message` 在 `_on_stop_clicked()` 之前设置截断哨兵（对齐 _delete_message 模式）
- F2: `_persist_session_after_mutation` 空会话分支 return 前同样设置哨兵（防御纵深，
  调用方仅 _truncate_session_from_user_round / _delete_user_round，均为截断路径）

运行: uv run pytest tests/widgets/test_undo_to_empty_sentinel.py -v
"""

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import plugins.qt_frontend.main_widget as mw
from plugins.qt_frontend.widgets.ui_helpers import is_session_empty
from plugins.session_backend.core.conversation.chat_session import ChatSession, SessionManager


def _make_widget(initial_messages: list) -> mw.OpenAIChatToolWindow:
    widget = mw.OpenAIChatToolWindow.__new__(mw.OpenAIChatToolWindow)
    widget.session_manager = SessionManager()
    session = ChatSession(messages=list(initial_messages))
    widget.session_manager.sessions.append(session)
    widget.session_manager.current_index = 0
    widget._is_destroyed = False
    widget._notify_history_data_changed = MagicMock()
    widget._report_history_write_failure = MagicMock()
    widget._refresh_chat_tree = MagicMock()
    widget.history_manager = MagicMock()
    widget.history_manager.flush = MagicMock()
    widget._truncation_sentinel = None
    widget._history_preview_messages = None
    widget._current_session_id = session.session_id
    widget._current_project = None
    widget._session_dirty = False
    return widget


def test_empty_session_mutation_sets_sentinel():
    """F2：撤销至空后 _persist_session_after_mutation 必须设置截断哨兵"""
    widget = _make_widget([
        {"role": "user", "content": "q1"},
        {"role": "assistant", "content": "a1"},
    ])
    session = widget.session_manager.get_current_session()

    # 模拟 _truncate_session_from_user_round 的截断：round 0 → cutoff 0 → 清空
    session.set_messages([], preserve_compaction=False)
    widget._persist_session_after_mutation()

    sentinel = widget._truncation_sentinel
    assert sentinel is not None, (
        "撤销至空会话后必须设置截断哨兵，否则 old worker finalize 会复活已撤销消息"
    )
    assert sentinel.get("session_id") == session.session_id
    assert sentinel.get("messages_len") == 0


def test_old_worker_finalize_blocked_after_undo_to_empty():
    """端到端：撤销至空 + 持久化后，old worker 快照必须被哨兵拦截"""
    old_snapshot = [
        {"role": "user", "content": "q1"},
        {"role": "assistant", "content": "partial reply"},
    ]
    widget = _make_widget(old_snapshot)
    session = widget.session_manager.get_current_session()

    # 撤销至空 + 持久化（应设哨兵）
    session.set_messages([], preserve_compaction=False)
    widget._persist_session_after_mutation()

    # old worker finalize 回调到达
    applied = widget._apply_interrupted_messages_to_session(list(old_snapshot))

    assert applied is False, "哨兵必须拦截 old worker 快照"
    revived = widget.session_manager.get_current_session().messages
    assert len(revived) == 0, (
        f"已撤销消息被复活：{len(revived)} 条重新写回 session —— UI 卡片已删但消息列表仍存在"
    )


def test_old_worker_cannot_restore_an_undone_turn_during_history_write():
    kept = [{"role": "user", "content": "保留", "params": {}}]
    original = [*kept, {"role": "user", "content": "已撤销"}]
    widget = _make_widget(kept)
    session = widget.session_manager.get_current_session()
    applied = []

    def store(*args, **kwargs):
        applied.append(widget._apply_interrupted_messages_to_session(original))
        return True

    widget.history_manager.update_session_by_id.side_effect = store
    widget._persist_session_after_mutation()
    assert applied == [False]
    assert session.messages == kept
    assert widget._truncation_sentinel["messages_len"] == 1
    assert not widget._session_dirty


def test_rejected_truncation_stays_dirty_and_protected_until_retry():
    widget = _make_widget([{"role": "user", "content": "保留"}])
    session = widget.session_manager.get_current_session()
    history = widget.history_manager
    history.update_session_by_id.return_value = False
    history.save_session.side_effect = [False, True]
    widget._persist_session_after_mutation()
    assert widget._session_dirty
    assert widget._current_session_id == session.session_id
    widget._report_history_write_failure.assert_called_once()
    assert widget._truncation_sentinel["session_id"] == session.session_id
    widget._persist_session_after_mutation()
    assert history.save_session.call_count == 2
    assert not widget._session_dirty


@pytest.mark.parametrize("streaming", [False, True])
def test_undo_interrupted_replayed_turn_and_restore(qapp, streaming):
    """中止快照重复同一提问时，撤销、迟到快照和恢复都以一次输入为准。"""
    from types import SimpleNamespace

    from PyQt5.QtWidgets import QVBoxLayout, QWidget

    from plugins.session_backend.core.conversation.message_content import find_turn_index, group_messages_for_display

    earlier = {"role": "user", "content": "继续", "_turn_id": "earlier"}
    hook = {"role": "user", "content": "本轮上下文", "_hook_event": "PreUserMessage"}
    target = {"role": "user", "content": "继续", "_turn_id": "target", "ts_ms": 42}
    partial = {"role": "assistant", "content": "半截回答", "_partial": True}
    widget = _make_widget([earlier])
    session = widget.session_manager.get_current_session()
    snapshot = [earlier, hook, target, hook.copy(), target.copy(), partial]
    assert widget._apply_interrupted_messages_to_session(snapshot)
    assert find_turn_index(session.messages, "target") == 1

    container = QWidget()
    widget.chat_layout = QVBoxLayout(container)
    before, card, reply = (QWidget() for _ in range(3))
    for item in (before, card, reply):
        widget.chat_layout.addWidget(item)
    before.role = card.role = "user"
    reply.role = "assistant"
    widget._visible_batch_start = 0
    widget._visible_batch_end = 3
    card._turn_id = "target"
    card._round_index = 1
    card._message_index = 1
    card.get_plain_text = lambda: "继续"
    widget._message_batch = group_messages_for_display(session.messages)
    widget._batch_cards = [[before], [card], [reply]]
    widget._is_streaming = streaming
    stopped = []

    def stop():
        stopped.append((widget._truncation_sentinel, len(session.messages)))
        assert not widget._apply_interrupted_messages_to_session(snapshot)
        widget._is_streaming = False

    widget._on_stop_clicked = stop
    widget.backend = SimpleNamespace(tool_resources=None)
    widget._finalize_local_session_mutation = MagicMock()
    widget._show_undo_delete_card = MagicMock()
    widget._restore_input_after_undo = MagicMock()
    widget._update_history_questions_badge = MagicMock()
    widget._build_user_prefix_cache()
    widget._undo_from_message(card)

    assert len(stopped) == int(streaming)
    if streaming:
        guard, original_length = stopped[0]
        assert guard["session_id"] == session.session_id
        assert guard["messages_len"] == original_length > 1
    assert widget.chat_layout.count() == 1 and widget.chat_layout.itemAt(0).widget() is before
    assert [msg.get("_turn_id") for msg in session.messages] == ["earlier"]
    widget._restore_input_after_undo.assert_called_once()
    assert not widget._apply_interrupted_messages_to_session(snapshot)
    entry = widget._undo_store().peek()
    assert [msg["content"] for msg in entry.messages] == ["本轮上下文", "继续", "半截回答"]
    widget._render_restored_undo_region = MagicMock(return_value=True)
    widget._persist_restored_session = MagicMock()
    widget._scroll_to_bottom = MagicMock()
    assert widget._restore_undo_entry(session, entry)
    assert find_turn_index(session.messages, "target") == 1


def test_last_question_cleanup_retries_and_cannot_be_saved_by_late_finalize():
    hooks = [
        {"role": "user", "content": "初始化", "_hook_event": "SessionStart"},
        {"role": "user", "content": "<team-mail-hook>内部邮件</team-mail-hook>", "_hook_event": "TeamMail"},
    ]
    widget = _make_widget(hooks)
    session = widget.session_manager.get_current_session()
    session.metadata["_ephemeral_session"] = True
    session._has_user_message_cached = True
    widget._current_session_id = "different-session"
    remove = widget.history_manager.delete_history_by_id
    remove.side_effect = [False, True]

    widget._persist_session_after_mutation()
    assert not is_session_empty(ChatSession(messages=[{"role": "assistant", "content": "答复"}]))
    assert is_session_empty(session)
    assert widget._session_dirty
    assert widget._auto_save_current_session() is None
    assert remove.call_count == 2
    remove.assert_called_with(session.session_id, missing_ok=True)
    widget._notify_history_data_changed.assert_called_once()
    widget._refresh_chat_tree.assert_called_once()
    assert widget._current_session_id is None
    widget._session_dirty = True
    widget._save_current_session_to_history()
    widget.history_manager.save_session.assert_not_called()
    widget.history_manager.update_session_by_id.assert_not_called()


def test_clear_removes_sqlite_history_and_restore_reuses_session_id(tmp_path, monkeypatch, qapp):
    from plugins.storage_backend.store.session_store import SessionStore
    from plugins.storage_backend.utils import history_manager
    from plugins.storage_backend.utils.db_manager import DatabaseManager

    monkeypatch.setattr(SessionStore, "_instance", None)
    monkeypatch.setattr(DatabaseManager, "_instance", None)
    monkeypatch.setattr(SessionStore, "_start_background_maintenance", lambda *args: None)
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(history_manager.HistoryManager, "_init_storage", lambda self: None)
    store = SessionStore(str(tmp_path))
    try:
        manager = history_manager.HistoryManager()
        manager._session_store = store
        manager._use_sqlite = True
        widget = _make_widget([{"role": "user", "content": "提问", "_turn_id": "one"}])
        widget.history_manager = manager
        widget._current_project = "测试"
        widget._get_current_worktree_path = lambda: ""
        widget._schedule_gc_hook = MagicMock()
        widget._finalize_local_session_mutation = MagicMock()
        widget._is_streaming = True
        session = widget.session_manager.get_current_session()
        original = list(session.messages)
        sid = session.session_id
        assert store.save_session({"session_id": "other", "messages": original})
        manager.save_session(original, session_id=sid)
        manager.flush()
        assert store.get_session(sid)["messages"][0]["content"] == "提问"

        # 模拟旧 worker 的快照。新历史在变更时已经提交，无待写快照。
        def stop():
            assert not widget._apply_interrupted_messages_to_session(original)
            widget._is_streaming = False

        widget._on_stop_clicked = stop
        manager.update_session_by_id(sid, original)
        assert manager._pending_save_session_id is None
        assert store.get_full_messages(sid)[0]["_turn_id"] == "one"
        widget._message_batch = [original]
        widget._batch_cards = [[MagicMock()]]
        widget._handle_clear_command("")
        assert widget._message_batch == widget._batch_cards == []
        assert widget._user_prefix_cache == [0]
        assert manager.find_index_by_session_id(sid) is None
        assert manager._pending_save_session_id is None
        assert not widget._apply_interrupted_messages_to_session(original)
        manager.flush()
        assert store.get_session(sid) is None
        assert store.get_session("other")["messages"][0]["content"] == "提问"

        session.set_messages(original, preserve_compaction=False)
        widget._persist_restored_session(session)
        manager.flush()
        assert store.get_session(sid)["messages"][0]["_turn_id"] == "one"
        assert {r["session_id"] for r in manager.get_history_list()} == {sid, "other"}
        # 会话已掉出轻量索引时，仍按真实 ID 清理数据库。
        manager._history_sessions.pop(manager.find_index_by_session_id(sid))
        session.clear()
        widget._persist_session_after_mutation()
        manager.flush()
        assert store.get_session(sid) is None
        assert store.get_session("other") is not None

        # 旧版清空会留下空正文，启动维护保留仍有压缩上下文或实际消息的记录。
        assert store._db.execute_sql(
            "INSERT INTO sessions(session_id, messages) VALUES (?, ?)", ("old-empty", "[]")
        )[0]
        assert store.save_session({"session_id": "compacted", "messages": [], "compaction_cache": {"summary": "摘要"}})
        manager.flush()
        monkeypatch.setattr(store, "_check_and_repair_database", lambda conn: None)
        store._background_maintenance("incremental")
        assert store.get_session("old-empty") is None
        assert store.get_session("compacted")["compaction_cache"]["summary"] == "摘要"
        assert store.get_session("other")["messages"][0]["content"] == "提问"
    finally:
        store.close()



def test_rejected_restore_does_not_publish_a_nonexistent_history():
    widget = _make_widget([{"role": "user", "content": "恢复"}])
    widget._session_dirty = True
    widget._get_current_worktree_path = lambda: ""
    session = widget.session_manager.get_current_session()
    history = widget.history_manager
    history.update_session_by_id.return_value = False
    history.save_session.side_effect = [False, True]
    widget._persist_restored_session(session)
    assert widget._session_dirty
    widget._report_history_write_failure.assert_called_once()
    widget._notify_history_data_changed.assert_not_called()
    widget._persist_restored_session(session)
    assert not widget._session_dirty
    widget._notify_history_data_changed.assert_called_once()
