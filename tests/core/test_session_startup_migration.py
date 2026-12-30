"""数据库升级的就绪、并发、恢复和 Qt 响应性回归。"""

import sqlite3
import threading
from contextlib import closing

import pytest
from PyQt5.QtCore import QEventLoop, QObject, QTimer

from plugins.storage_backend.store import serde
from plugins.storage_backend.store.session_store import SessionStore
from plugins.qt_frontend.utils import preheat
from plugins.storage_backend.utils.db_manager import DatabaseManager


@pytest.fixture
def legacy(tmp_path, monkeypatch):
    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(SessionStore, "_instance", None)
    monkeypatch.setattr(DatabaseManager, "_instance", None)
    monkeypatch.setattr(SessionStore, "_start_background_maintenance", lambda *args: None)
    with closing(sqlite3.connect(tmp_path / "sessions.db")) as conn:
        conn.execute("PRAGMA page_size=4096")
        conn.execute("PRAGMA auto_vacuum=NONE")
        conn.execute("""CREATE TABLE sessions(session_id TEXT PRIMARY KEY, title TEXT, messages TEXT,
            system_prompt TEXT, compaction_state TEXT, compaction_cache TEXT, message_count INTEGER DEFAULT 0,
            created_at TEXT, updated_at TEXT, team_run_id TEXT)""")
        data = serde.serialize([{"role": "user", "content": "旧消息", "timestamp": "2026-11-21 07:49:10"}])
        conn.executemany(
            "INSERT INTO sessions(session_id,messages,team_run_id) VALUES(?,?,'team')",
            [(str(i), data) for i in range(70)],
        )
        conn.commit()
    yield str(tmp_path)
    if SessionStore._instance is not None:
        SessionStore._instance.close()


def test_open_without_decoding_and_resume(legacy, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(serde, "deserialize", lambda *_: pytest.fail("启动期解码了旧正文"))
        store = SessionStore(legacy)
    assert store.is_initialized
    assert store.get_full_messages("1")[0]["content"] == "旧消息"
    with closing(sqlite3.connect(store._db_path)) as conn:
        for pragma, expected in (("journal_mode", "wal"), ("auto_vacuum", 0), ("page_size", 4096)):
            assert conn.execute(f"PRAGMA {pragma}").fetchone()[0] == expected
        assert store._execute("PRAGMA synchronous")[1][0]["synchronous"] == 2
        assert conn.execute("SELECT count(*) FROM session_maintenance_pending").fetchone()[0] == 70
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='idx_project_updated'").fetchone()
        original = store._prepare_backfill
        seen = []

        def interrupt(db, sid, recompress):
            seen.append(sid)
            assert not db.in_transaction and recompress
            if len(seen) == 3:
                store._maintenance_stop.set()
            return original(db, sid, recompress)

        with monkeypatch.context() as patch:
            patch.setattr(store, "_prepare_backfill", interrupt)
            store._backfill_sessions(conn, store._maintenance_stop)
        assert conn.execute("SELECT count(*) FROM session_maintenance_pending").fetchone()[0] == 68
    store.close()
    store = SessionStore.get_instance(legacy)
    store._background_maintenance()
    with closing(sqlite3.connect(store._db_path)) as conn:
        assert conn.execute("SELECT count(*) FROM session_maintenance_pending").fetchone()[0] == 0
        assert (
            conn.execute(
                "SELECT count(*) FROM sessions WHERE first_user_msg='旧消息' AND "
                "last_user_ts=first_user_ts AND last_user_ts='2026-11-21 07:49:10'"
            ).fetchone()[0]
            == 70
        )
        assert conn.execute("PRAGMA page_size").fetchone()[0] == 4096
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_foreground_save_wins(legacy, monkeypatch):
    store = SessionStore(legacy)
    original = serde.serialize
    writes = []

    def concurrent(data, level=3):
        if level == 19 and not writes:
            writes.append(
                store.save_session({"session_id": "0", "messages": [{"role": "user", "content": "最新内容"}]})
            )
            return b"short"
        return original(data, level=level)

    monkeypatch.setattr(serde, "serialize", concurrent)
    store._background_maintenance()
    assert writes == [True]
    assert store.get_full_messages("0")[0]["content"] == "最新内容"
    assert (
        store._execute("SELECT first_user_msg FROM sessions WHERE session_id='0'")[1][0]["first_user_msg"] == "最新内容"
    )


def test_retry_after_schema_failure(legacy, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(DatabaseManager, "create_table", lambda *_: (False, "test failure"))
        assert not SessionStore.get_instance(legacy).is_initialized
        assert not DatabaseManager().is_connected
    assert SessionStore.get_instance(legacy).is_initialized


def test_async_upgrade_keeps_qt_responsive(legacy, qapp, monkeypatch):
    loop = QEventLoop()
    owner = QObject()
    entered = threading.Event()
    release = threading.Event()
    workers = []
    results = []
    beats = []
    original = SessionStore._migrate_user_columns

    def slow_migration(store, conn):
        workers.append(threading.get_ident())
        entered.set()
        if not release.wait(5):
            raise TimeoutError
        original(store, conn)

    monkeypatch.setattr(SessionStore, "_migrate_user_columns", slow_migration)

    def beat():
        if entered.is_set() and not release.is_set():
            beats.append(1)
            if len(beats) == 5:
                release.set()

    def finish(ok):
        results.append((ok, threading.get_ident()))
        loop.quit()

    timer = QTimer(owner)
    timer.timeout.connect(beat)
    timer.start(5)
    QTimer.singleShot(7000, loop.quit)
    try:
        preheat.open_session_store_async(owner, lambda: finish(True), lambda: finish(False))
        loop.exec_()
    finally:
        release.set()
        timer.stop()
    assert len(beats) == 5
    assert len(workers) == 1 and workers[0] != threading.get_ident()
    assert results == [(True, threading.get_ident())]


def test_failure_callback_can_retry(qapp, monkeypatch):
    loop = QEventLoop()
    owner = QObject()
    events = []

    def open_store():
        if not events:
            raise RuntimeError("test error")

    def failed():
        events.append("error")
        if len(events) == 1:
            preheat.open_session_store_async(owner, ready, failed)
        else:
            loop.quit()

    def ready():
        events.append("ready")
        loop.quit()

    monkeypatch.setattr(preheat, "_preheat_session_store", open_store)
    QTimer.singleShot(3000, loop.quit)
    preheat.open_session_store_async(owner, ready, failed)
    loop.exec_()
    assert events == ["error", "ready"]


def test_destroyed_owner_does_not_resume(qapp, monkeypatch):
    from PyQt5 import sip

    owner = QObject()
    started = threading.Event()
    release = threading.Event()
    callbacks = []
    threads = []

    def block():
        threads.append(threading.current_thread())
        started.set()
        release.wait(3)

    monkeypatch.setattr(preheat, "_preheat_session_store", block)
    preheat.open_session_store_async(owner, lambda: callbacks.append(True), lambda: callbacks.append(False))
    try:
        assert started.wait(2)
        sip.delete(owner)
    finally:
        release.set()
    threads[0].join(3)
    assert not threads[0].is_alive()
    loop = QEventLoop()
    QTimer.singleShot(20, loop.quit)
    loop.exec_()
    assert callbacks == []


def test_startup_io_falls_back_when_thread_unavailable(qapp, monkeypatch):
    owner = QObject()
    events = []

    def refuse_start(thread):
        assert thread.name == "startup-logging"
        raise RuntimeError("无法启动工作线程")

    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", refuse_start)
        preheat.run_startup_io(
            owner,
            lambda: events.append("logging"),
            lambda: events.append("continue"),
            lambda: events.append("error"),
            name="startup-logging",
        )
    assert events == ["logging", "continue"]
