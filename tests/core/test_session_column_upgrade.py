"""会话补列按阶段提交，中断不能留下半批列或覆盖其他连接写入的值。"""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from plugins.storage_backend.store.session_store import SessionStore
from plugins.storage_backend.utils.db_manager import DatabaseManager
from tests.core.test_session_startup_migration import legacy as legacy


def _on_connection(monkeypatch, setup):
    connect = DatabaseManager.connect

    def wrapped(manager, path):
        result = connect(manager, path)
        setup(manager._conn)
        return result

    monkeypatch.setattr(DatabaseManager, "connect", wrapped)


def test_partial_schema_and_second_open_use_one_probe_per_migration(legacy, monkeypatch):
    with closing(sqlite3.connect(Path(legacy) / "sessions.db")) as db, db:
        db.execute("ALTER TABLE sessions ADD COLUMN last_api_prompt_tokens INTEGER DEFAULT 42")
        original = db.execute("SELECT messages FROM sessions WHERE session_id='1'").fetchone()[0]
    trace = []
    _on_connection(monkeypatch, lambda conn: conn.set_trace_callback(trace.append))
    for reopen in (False, True):
        trace.clear()
        store = SessionStore.get_instance(legacy)
        assert store.is_initialized
        # 普通列一次，带回填登记的独立事务一次。
        assert trace.count("PRAGMA table_info(sessions)") == 2
        if reopen:
            assert not any(sql.startswith("ALTER TABLE sessions") for sql in trace)
        db = store._db._conn
        columns = {row[1]: row[4] for row in db.execute("PRAGMA table_info(sessions)")}
        assert columns["last_api_message_count"] == columns["last_api_prompt_from_usage"] == "NULL"
        assert columns["metadata"] == "'{}'"
        row = db.execute(
            "SELECT messages,team_run_id,last_api_prompt_tokens,last_api_prompt_from_usage,pinned,metadata "
            "FROM sessions WHERE session_id='1'"
        ).fetchone()
        assert tuple(row) == (original, "team", 42, None, 0, "{}")
        store.close()


@pytest.mark.parametrize("phase", ["ordinary", "backfill", "tail", "verify"])
def test_failed_column_batch_rolls_back_and_retries(legacy, monkeypatch, phase):
    remaining = 2 if phase == "ordinary" else None

    def reject(action, arg1, arg2, *_):
        nonlocal remaining
        if phase == "verify" and action == sqlite3.SQLITE_READ and (arg1, arg2) == ("sessions", "title"):
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_INSERT and arg1 == "session_maintenance_pending":
            if phase == "backfill":
                return sqlite3.SQLITE_DENY
            if phase == "tail":
                remaining = 2
        if action == sqlite3.SQLITE_ALTER_TABLE and arg2 == "sessions" and remaining is not None:
            remaining -= 1
            if remaining == 0:
                return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    with monkeypatch.context() as patch:
        _on_connection(patch, lambda conn: conn.set_authorizer(reject))
        assert not SessionStore.get_instance(legacy).is_initialized
        assert not DatabaseManager().is_connected
    with closing(sqlite3.connect(Path(legacy) / "sessions.db")) as db:
        names = {row[1] for row in db.execute("PRAGMA table_info(sessions)")}
        assert ("project" in names) == (phase != "ordinary")
        assert ("first_user_msg" in names) == (phase in ("tail", "verify"))
        assert "pinned" not in names
    store = SessionStore.get_instance(legacy)
    assert store.is_initialized and store.get_full_messages("1")[0]["content"] == "旧消息"
    assert store._db._conn.execute("SELECT COUNT(*) FROM session_maintenance_pending").fetchone()[0] == 70


def test_peer_can_supply_a_column_between_transactions(legacy, monkeypatch):
    migrate = SessionStore._migrate_user_columns

    def interleave(store, conn):
        migrate(store, conn)
        with closing(sqlite3.connect(store._db_path, timeout=0)) as peer, peer:
            peer.execute("ALTER TABLE sessions ADD COLUMN pinned INTEGER DEFAULT 0")
            peer.execute("UPDATE sessions SET pinned=1 WHERE session_id='1'")

    monkeypatch.setattr(SessionStore, "_migrate_user_columns", interleave)
    store = SessionStore.get_instance(legacy)
    assert store.is_initialized
    row = store._db._conn.execute("SELECT pinned,metadata FROM sessions WHERE session_id='1'").fetchone()
    assert tuple(row) == (1, "{}")
