"""SQLite 顶层保存点和外层事务的提交时机保持一致。"""

import sqlite3
from contextlib import closing

import pytest

from plugins.storage_backend.utils.db_manager import DatabaseManager


def test_only_open_transactions_schedule_commit(tmp_path, monkeypatch):
    monkeypatch.setattr(DatabaseManager, "_instance", None)
    db = DatabaseManager()
    path = tmp_path / "timer.db"
    db.connect(str(path))
    scheduled = []
    monkeypatch.setattr(db, "_start_timer", lambda: scheduled.append(True))
    observer = sqlite3.connect(path)
    try:
        db.execute_sql("CREATE TABLE t(id INTEGER PRIMARY KEY)")
        for i in range(10):
            assert db.execute_sql("INSERT INTO t VALUES (?)", (i,)) == (True, 1)
            assert db.flush()
        assert not scheduled
        assert observer.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 10
        db._conn.execute("BEGIN")
        assert db.execute_sql("INSERT INTO t VALUES (10)") == (True, 1)
        assert scheduled == [True]
        assert not db.execute_sql("INSERT INTO t VALUES (10)")[0]
        assert observer.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 10
        assert db.flush()
        assert observer.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 11
    finally:
        observer.close()
        db.close()


@pytest.fixture
def database(tmp_path, monkeypatch):
    monkeypatch.setattr(DatabaseManager, "_instance", None)
    db = DatabaseManager()
    assert db.connect(str(tmp_path / "source.db"))
    assert db.execute_sql("CREATE TABLE t(id INTEGER PRIMARY KEY)")[0]
    try:
        yield db
    finally:
        if db._conn is not None:
            db._conn.rollback()
        db.close()


def test_reconnect_keeps_an_uncommitted_database_for_retry(database, tmp_path, monkeypatch):
    db = database
    old = db._conn
    monkeypatch.setattr(db, "_start_timer", lambda: None)
    old.execute("PRAGMA foreign_keys=ON")
    old.execute("CREATE TABLE child(parent INTEGER REFERENCES t(id) DEFERRABLE INITIALLY DEFERRED)")
    old.execute("BEGIN")
    assert db.execute_sql("INSERT INTO child VALUES (7)") == (True, 1)
    assert not db.flush()
    assert not db.backup_to(str(tmp_path / "backup.db"))[0]

    with pytest.raises(RuntimeError, match="未提交"):
        db.connect(str(tmp_path / "other.db"))
    assert db._conn is old and db._pending_commit and old.in_transaction
    assert not (tmp_path / "other.db").exists() and not (tmp_path / "backup.db").exists()
    assert db.execute_sql("INSERT INTO t VALUES (7)") == (True, 1)
    assert db.flush() and db.connect(str(tmp_path / "other.db"))
    with closing(sqlite3.connect(tmp_path / "source.db")) as observer:
        assert observer.execute("SELECT parent FROM child").fetchall() == [(7,)]


def test_reentrant_close_cannot_rollback_an_atomic_write(database, tmp_path):
    with database.atomic_write() as conn:
        conn.execute("INSERT INTO t VALUES (1)")
        database.close()
        assert database.is_connected
        with pytest.raises(RuntimeError, match="未提交"):
            database.connect(str(tmp_path / "other.db"))
    with closing(sqlite3.connect(tmp_path / "source.db")) as observer:
        assert observer.execute("SELECT id FROM t").fetchall() == [(1,)]


def test_a_retired_timer_cannot_commit_the_next_write(database, tmp_path, monkeypatch):
    db = database
    monkeypatch.setattr(db, "COMMIT_DELAY_SECONDS", 60)
    db._conn.execute("BEGIN")
    assert db.execute_sql("INSERT INTO t VALUES (1)")[0]
    first = db._commit_timer
    assert first is not None
    following = None
    try:
        assert db.flush()
        db._conn.execute("BEGIN")
        assert db.execute_sql("INSERT INTO t VALUES (2)")[0]
        following = db._commit_timer
        assert following is not None and following is not first
        # 模拟已经唤醒、在显式提交之后才拿到写锁的上一个回调。
        first.function(*first.args, **first.kwargs)
        assert db._commit_timer is following and db._pending_commit
        with closing(sqlite3.connect(tmp_path / "source.db")) as observer:
            assert observer.execute("SELECT id FROM t").fetchall() == [(1,)]
            assert db.flush()
            assert observer.execute("SELECT id FROM t ORDER BY id").fetchall() == [(1,), (2,)]
    finally:
        first.cancel()
        if following is not None:
            following.cancel()


@pytest.mark.parametrize("sql", ["VACUUM", "CREATE TABLE t(id INTEGER)"])
def test_failed_maintenance_cannot_rollback_an_earlier_write(database, tmp_path, monkeypatch, sql):
    db = database
    monkeypatch.setattr(db, "_start_timer", lambda: None)
    db._conn.execute("BEGIN")
    assert db.execute_sql("INSERT INTO t VALUES (9)") == (True, 1)
    with monkeypatch.context() as broken:
        broken.setattr(db, "_commit_now", lambda: False)
        assert not db.execute_sql(sql)[0]
        assert db._pending_commit and db._conn.in_transaction
    assert db.flush()
    with closing(sqlite3.connect(tmp_path / "source.db")) as observer:
        assert observer.execute("SELECT id FROM t").fetchall() == [(9,)]


def test_backup_rejects_an_active_transaction_or_the_same_database(database, monkeypatch, tmp_path):
    from unittest.mock import Mock

    db = database
    source = db._conn
    target = tmp_path / "copy.db"
    with monkeypatch.context() as patch:
        # 真正对同库或自身未提交事务执行 SQLite backup 可能一直等待。只检查是否进入备份。
        proxy = Mock(wraps=source)
        proxy.backup = Mock()
        proxy.in_transaction = False
        patch.setattr(db, "_conn", proxy)
        assert not db.backup_to(str(tmp_path / "source.db"))[0]
        proxy.in_transaction = True
        assert not db.backup_to(str(target))[0]
        proxy.backup.assert_not_called()
        assert not target.exists()
    assert db.execute_sql("INSERT INTO t VALUES (8)")[0]
    assert db.backup_to(str(target))[0]
    with closing(sqlite3.connect(target)) as backup:
        assert backup.execute("SELECT id FROM t").fetchall() == [(8,)]


@pytest.mark.parametrize("kind", ["regular", "immediate", "atomic", "backup"])
def test_operation_waiting_on_the_old_connection_cannot_use_the_new_database(database, tmp_path, monkeypatch, kind):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event, get_ident

    db = database
    old_lock = db._write_lock
    ready, proceed = Event(), Event()
    main_thread = get_ident()

    class Gate:
        def __enter__(self):
            if get_ident() != main_thread:
                ready.set()
                assert proceed.wait(5)
            return old_lock.__enter__()

        def __exit__(self, *exc):
            return old_lock.__exit__(*exc)

    def write():
        sql = "INSERT INTO t VALUES (7)"
        if kind == "regular":
            return db.execute_sql(sql)[0]
        if kind == "immediate":
            return db.execute_sql_immediate(sql)[0]
        if kind == "backup":
            return db.backup_to(str(tmp_path / "old-backup.db"))[0]
        try:
            with db.atomic_write() as conn:
                conn.execute(sql)
        except RuntimeError:
            return False
        return True

    monkeypatch.setattr(db, "_write_lock", Gate())
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(write)
        try:
            assert ready.wait(5)
            assert db.connect(str(tmp_path / "new.db"))
            assert db.execute_sql("CREATE TABLE t(id INTEGER)")[0]
        finally:
            proceed.set()
        assert not future.result(timeout=5)
    assert db.execute_sql("SELECT id FROM t") == (True, [])
    assert not (tmp_path / "old-backup.db").exists()


def test_current_timer_still_commits_without_explicit_flush(database, monkeypatch, tmp_path):
    db = database
    monkeypatch.setattr(db, "COMMIT_DELAY_SECONDS", 0.05)
    with db._write_lock:
        db._conn.execute("BEGIN")
        assert db.execute_sql("INSERT INTO t VALUES (11)")[0]
        timer = db._commit_timer
    assert timer is not None
    timer.join(timeout=5)
    assert not timer.is_alive() and not db._pending_commit and db._commit_timer is None
    with closing(sqlite3.connect(tmp_path / "source.db")) as observer:
        assert observer.execute("SELECT id FROM t").fetchall() == [(11,)]
