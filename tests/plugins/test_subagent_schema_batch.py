"""子任务插件建库应在本命名空间一次提交，异常和旧版存储仍可重试。"""

import pytest

from plugins.session_storage.utils.db_manager import DatabaseManager
from tests.plugins.test_subagent_threads import AgentThreadStore, store as thread_store


@pytest.fixture
def store(thread_store):
    return thread_store


def test_schema_batch_has_one_transaction(store):
    conn = DatabaseManager()._conn
    assert conn is not None
    sql = []
    conn.set_trace_callback(sql.append)
    try:
        store.ensure()
        before = len(sql)
        store.ensure()
        assert len(sql) == before
    finally:
        conn.set_trace_callback(None)
    ddl = [index for index, stmt in enumerate(sql) if stmt.startswith("CREATE ")]
    assert len(ddl) == 12
    assert sql[min(ddl) - 1] == "BEGIN IMMEDIATE"
    assert sql[max(ddl) + 1] == "COMMIT"
    assert not any(stmt == "COMMIT" for stmt in sql[min(ddl) : max(ddl)])


def test_schema_batch_falls_back_on_legacy_storage(store, monkeypatch):
    monkeypatch.setattr(store.db, "ensure_schema", None)
    store.ensure()
    store.execute(f"SELECT created_at FROM {store.inbox}")
    fresh = AgentThreadStore(store.db, "new")
    fresh.ensure()
    assert fresh.ready


@pytest.mark.parametrize(
    "invalid",
    [
        "CREATE TABLE IF NOT EXISTS other_table (id INTEGER)",
        "CREATE INDEX IF NOT EXISTS other_idx ON plugin_system_subagent_demo (id)",
        "CREATE INDEX IF NOT EXISTS plugin_system_subagent_idx ON other_table (id)",
        "CREATE TABLE IF NOT EXISTS plugin_system_subagent_demo2 (bad syntax syntax,)",
        "DELETE FROM plugin_system_subagent_demo",
        "CREATE TABLE IF NOT EXISTS plugin_system_subagent_demo2 (id INTEGER); SELECT 1",
    ],
)
def test_invalid_batch_leaves_no_partial_table(store, invalid):
    db = store.db
    create = f"CREATE TABLE IF NOT EXISTS {db.table('demo')} (id INTEGER)"
    assert not db.ensure_schema([create, invalid])[0]
    assert not db.execute(f"SELECT id FROM {db.table('demo')}")[0]
    assert not db.execute_batch_immediate([(create, ())])[0]
    assert db.ensure_schema([create])[0]


def test_revoked_schema_access_is_rechecked(store, monkeypatch):
    def revoked():
        raise PermissionError("已撤销")

    monkeypatch.setattr(store.db, "_check_access", revoked)
    with pytest.raises(PermissionError):
        store.ensure()
    assert not store.ready
