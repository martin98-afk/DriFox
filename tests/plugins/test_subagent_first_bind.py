"""首次连接合并任务日志与线程建表，恢复逻辑仍由原入口执行。"""

import pytest

from plugins.session_storage.utils.db_manager import DatabaseManager
from tests.plugins.test_subagent_threads import runtime, store as thread_store


@pytest.fixture
def store(thread_store):
    return thread_store


def test_first_bind_schema_uses_one_commit(store):
    task = runtime.SubAgentTaskStore(store.db)
    conn = DatabaseManager()._conn
    assert conn is not None
    sql = []
    conn.set_trace_callback(sql.append)
    try:
        store.prepare_with_tasks(task)
        assert not store.ready
        task.import_legacy()
        store.recover_retired_service(task)
        assert store.ready
    finally:
        conn.set_trace_callback(None)
    ddl = [index for index, statement in enumerate(sql) if statement.startswith("CREATE ")]
    assert len(ddl) == 13
    assert sql[min(ddl) - 1] == "BEGIN IMMEDIATE"
    assert sql[max(ddl) + 1] == "COMMIT"
    assert "COMMIT" not in sql[min(ddl) : max(ddl)]
    assert task.save("first", "test", "request")
    assert store.execute(f"SELECT task_id FROM {task._table}") == [{"task_id": "first"}]


@pytest.mark.parametrize("legacy", [True, False])
def test_first_bind_retries_separately_on_old_or_failed_batch(store, monkeypatch, legacy):
    task = runtime.SubAgentTaskStore(store.db)
    real = store.db.ensure_schema
    counts = []

    def fail_combined(schema):
        counts.append(len(schema))
        return (False, "simulated failure") if len(schema) == 13 else real(schema)

    monkeypatch.setattr(store.db, "ensure_schema", None if legacy else fail_combined)
    store.prepare_with_tasks(task)
    assert not store.ready and not task._ready
    task.import_legacy()
    store.recover_retired_service(task)
    assert store.ready and task._ready
    assert counts == ([] if legacy else [13, 12])
