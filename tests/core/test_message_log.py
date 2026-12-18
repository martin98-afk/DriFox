"""真实 SQLite 消息日志的跨连接恢复、原子提交和历史操作。"""

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from app.core.store import message_log
from app.core.store.serde import serialize
from app.core.store.session_store import SessionStore
from app.utils.db_manager import DatabaseManager
from app.utils.history_manager import HistoryManager


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(SessionStore, "_instance", None)
    monkeypatch.setattr(DatabaseManager, "_instance", None)
    monkeypatch.setattr(SessionStore, "_start_background_maintenance", lambda *args: None)
    instance = SessionStore(str(tmp_path))
    assert instance.is_initialized
    yield instance
    instance.close()


def history(store, monkeypatch, tmp_path):
    from app.utils import history_manager

    monkeypatch.setattr(history_manager, "get_app_data_dir", lambda: tmp_path)
    monkeypatch.setenv("LLM_SESSION_SQLITE", "0")
    hm = HistoryManager()
    hm._session_store = store
    hm._use_sqlite = True
    return hm


def test_edit_delete_undo_truncate_and_duplicate_positions(store):
    repo = store.session_repo
    conn = store._db._conn
    original = [{"role": "user", "content": str(i), "_turn_id": str(i)} for i in range(10)]
    original[1]["arguments"] = {"key": "第一个"}
    original[2]["arguments"] = {"key": "第二个"}
    original.append(dict(original[-1]))
    record = {"session_id": "s", "messages": original}
    assert repo.save(record)
    before = conn.execute("SELECT digest, body FROM session_message_objects").fetchall()
    assert len(before) == 10
    assert repo.save(record)
    assert conn.execute("SELECT count(*) FROM session_message_events").fetchone()[0] == 1

    edited = [dict(m) for m in original]
    edited[4]["content"] = "中部编辑"
    record["messages"] = edited
    assert repo.save(record)
    assert repo.get("s")["messages"][4]["content"] == "中部编辑"
    assert tuple(
        conn.execute("SELECT position, removed, length(refs) FROM session_message_events WHERE revision=2").fetchone()
    ) == (4, 1, 32)
    light = repo.get("s")["messages"]
    removed = light.pop(1)
    record["messages"] = light
    assert repo.save(record)
    assert repo.get_full_messages("s")[1]["arguments"] == {"key": "第二个"}
    assert repo.get("s")["messages"][1]["_x_idx"] == 1
    light.insert(1, removed)
    assert repo.save(record)
    assert repo.get_full_messages("s")[1]["arguments"] == {"key": "第一个"}
    assert repo.get_full_messages("s")[2]["arguments"] == {"key": "第二个"}
    for target in [edited, edited[:4], [], original]:
        assert repo.save({"session_id": "s", "messages": target})
        assert [m["_turn_id"] for m in repo.get_full_messages("s")] == [m["_turn_id"] for m in target]
    assert set(before) <= set(conn.execute("SELECT digest, body FROM session_message_objects"))
    assert conn.execute("SELECT count(*) FROM session_message_objects").fetchone()[0] == 11
    assert repo.get_by_ids(["s"])["s"]["messages"][-1]["content"] == "9"
    assert repo.get_by_project("默认项目")[0]["messages"][4]["content"] == "4"


def test_busy_hook_display_marker_survives_message_log_reload(store):
    from app.core.conversation.message_content import group_messages_for_display

    messages = [
        {"role": "user", "content": "问题", "_turn_id": "turn-1"},
        {
            "role": "user",
            "content": "子代理已完成",
            "_turn_id": "event-1",
            "_hook_event": "SubAgentFinished",
            "_hook_injected": True,
        },
        {"role": "assistant", "content": "答复"},
    ]
    assert store.save_session({"session_id": "busy-hook", "messages": messages})

    restored = store.get_full_messages("busy-hook")

    assert restored[1]["_hook_injected"] is True
    assert all(not msg.get("_hook_injected") for batch in group_messages_for_display(restored) for msg in batch)


def test_atomic_legacy_migration_rollback_then_retry(store):
    conn = store._db._conn
    original = [{"role": "user", "content": "旧记录"}]
    blob = serialize(original)
    conn.execute("INSERT INTO sessions(session_id, messages) VALUES(?,?)", ("legacy", blob))
    conn.commit()
    assert store.get_session("legacy")["messages"] == original
    conn.execute("""CREATE TEMP TRIGGER abort_write BEFORE UPDATE ON sessions
                    BEGIN SELECT RAISE(ABORT,'模拟磁盘故障'); END""")
    changed = {"session_id": "legacy", "messages": original + [{"role": "assistant", "content": "答复"}]}
    assert not store.save_session(changed)
    assert conn.execute("SELECT messages FROM sessions").fetchone()[0] == blob
    assert conn.execute("SELECT count(*) FROM session_message_events").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM session_message_objects").fetchone()[0] == 0
    conn.execute("DROP TRIGGER abort_write")
    assert store.save_session(changed)
    assert message_log.read_messages(conn, "legacy", 1, 3) == original
    assert store.get_full_messages("legacy") == changed["messages"]


def test_process_exit_without_close_or_flush(tmp_path):
    # 跳过 Python 清理、Qt 关窗和定时器，另一进程直接从 WAL 恢复。
    code = """
import os, sys
from app.core.store.session_store import SessionStore
store = SessionStore(sys.argv[1])
assert store.save_session({"session_id":"s","messages":[{"role":"user","content":"q"}]})
assert store.append_stream_part("s","reasoning_content","think","m","c")
assert store.append_stream_part("s","content","one","m","c")
assert store.append_stream_part("s","content","two","m","c")
os._exit(0)
"""
    assert os.environ["QT_QPA_PLATFORM"] == "offscreen"
    subprocess.run([sys.executable, "-c", code, str(tmp_path)], check=True, cwd=Path(__file__).parents[2], timeout=20)
    conn = sqlite3.connect(tmp_path / "sessions.db")
    try:
        head = message_log.revision(conn.execute("SELECT messages FROM sessions").fetchone()[0])
        got = message_log.read_messages(conn, "s", head, 3)
        assert got[0]["content"] == "q"
        assert got[1]["_partial"] and got[1]["content"] == "onetwo"
        assert got[1]["reasoning_content"] == "think"
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        conn.close()


def test_immediate_updates_and_no_writes_on_flush(store, monkeypatch, tmp_path):
    hm = history(store, monkeypatch, tmp_path)
    messages = [{"role": "user", "content": str(i)} for i in range(16)]
    hm.save_session(messages, session_id="s")
    messages[3]["content"] = "新内容"
    assert hm.update_session_by_id("s", messages)
    assert hm.append_stream_part("s", "content", "片段", "", "")
    assert not hm.peek_session_record("s")["messages"]
    assert hm.get_session_by_session_id("s")["messages"][-1]["content"] == "片段"
    independent = sqlite3.connect(store._db_path)
    try:
        head = message_log.revision(independent.execute("SELECT messages FROM sessions").fetchone()[0])
        got = message_log.read_messages(independent, "s", head, 3)
        assert got[3]["content"] == "新内容" and got[-1]["content"] == "片段"
    finally:
        independent.close()
    assert hm._pending_save_session_id is None and hm._save_timer is None
    changes = store._db._conn.total_changes
    hm.flush()
    assert store._db._conn.total_changes == changes
    assert store._db._conn.execute("PRAGMA synchronous").fetchone()[0] == 2


def test_retry_isolated_by_session_and_delete_cancels_retry(store, monkeypatch, tmp_path):
    hm = history(store, monkeypatch, tmp_path)
    monkeypatch.setattr(hm, "_retry_later", lambda: None)
    real = store.save_session
    monkeypatch.setattr(store, "save_session", lambda r: r["session_id"] == "b" and real(r))
    with pytest.raises(OSError):
        hm.save_session([{"role": "user", "content": "a"}], session_id="a")
    hm.save_session([{"role": "user", "content": "b"}], session_id="b")
    assert store.get_session("b")["messages"][0]["content"] == "b"
    assert not hm.append_stream_part("a", "content", "1", "", "")
    assert not hm.append_stream_part("a", "content", "2", "", "")
    monkeypatch.setattr(store, "save_session", real)
    hm._retry_failed_writes()
    assert store.get_full_messages("a")[-1]["content"] == "12"
    assert hm.delete_history_by_id("a")
    hm._retry_failed_writes()
    for table in ("session_message_events", "session_message_objects", "session_stream_parts"):
        assert store._db._conn.execute(f"SELECT count(*) FROM {table} WHERE session_id='a'").fetchone()[0] == 0
    assert store.get_session("b")


def test_ui_updates_commit_before_close_and_do_not_duplicate_partial(store, monkeypatch, tmp_path):
    from app.core.conversation.chat_session import ChatSession, SessionManager
    from app.main_widget import OpenAIChatToolWindow

    window = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    window.session_manager = SessionManager()
    session = ChatSession()
    window.session_manager.sessions.append(session)
    window.session_manager.current_index = 0
    window.history_manager = history(store, monkeypatch, tmp_path)
    window._current_session_id = session.session_id
    window._current_project = "demo"
    window._window_id = "test"
    window._team_run_id = ""
    window._is_destroyed = False
    window._session_switched = False
    window._is_streaming = True
    window._round_model_snapshot = lambda: ("model", "config")
    window._get_current_worktree_path = lambda: ""
    window._resolve_session_project_fallback = lambda *a, **kw: "demo"
    window._update_node_preview = lambda: None
    window._notify_history_data_changed = lambda: None
    session.add_user_message("提问")
    window._on_user_added(session)
    assert store.get_full_messages(session.session_id)[0]["content"] == "提问"
    window._persist_stream_piece("reasoning_content", "思考")
    window._persist_stream_piece("content", "回")
    window._persist_stream_piece("content", "答")
    assert store.get_full_messages(session.session_id)[1]["content"] == "回答"
    session.add_assistant_message("回答")
    window._commit_message_change()
    got = store.get_full_messages(session.session_id)
    assert len(got) == 2 and "_partial" not in got[-1]
    changes = store._db._conn.total_changes
    window._session_switched = True
    window._persist_stream_piece("content", "过期")
    session.is_temp = True
    window._session_switched = False
    window._persist_stream_piece("content", "临时")
    assert store._db._conn.total_changes == changes


def test_no_changes_do_not_rewrite_session_or_metadata(store):
    record = {
        "session_id": "same", "messages": [{"role": "user", "content": "问题"}],
        "title": "标题", "pinned": True, "project": "项目",
    }
    repo = store.session_repo
    assert repo.save(record)
    conn = store._db._conn
    before = conn.total_changes
    old = conn.execute("SELECT messages, updated_at FROM sessions").fetchone()
    assert repo.save(record)
    assert repo.update_title("same", "标题")
    assert repo.update_project("same", "项目")
    assert repo.update_pinned("same", True)
    assert conn.total_changes == before
    assert conn.execute("SELECT messages, updated_at FROM sessions").fetchone() == old
    assert repo.update_title("same", "新标题")
    assert conn.total_changes == before + 1
    assert conn.execute("SELECT messages FROM sessions").fetchone()[0] == old[0]
