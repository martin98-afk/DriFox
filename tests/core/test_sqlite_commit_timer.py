"""SQLite 顶层保存点和外层事务的提交时机保持一致。"""

import sqlite3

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
