"""会话快照压缩边界与后台清理的生命周期。"""

import sqlite3
import threading
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock

import pytest

from plugins.storage_backend.store import session_repository
from plugins.storage_backend.store.subagent_log_repository import SubAgentLogRepository
from tests.core.test_session_store_subagent import store as store_fixture


@pytest.fixture
def store(store_fixture):
    return store_fixture


def test_large_light_snapshot_does_not_restore_removed_extra(store):
    repo = store.session_repo
    msg = {"role": "assistant", "content": "长回复" * 6500, "diff": "保留这份补丁"}
    tail = [{"role": "user", "content": str(i)} for i in range(3)]

    def save(messages):
        assert repo.save({"session_id": "large-light", "messages": messages})

    save([msg, *tail])
    light = repo.get("large-light")["messages"]
    save(light)
    snap = repo._digest_snapshot["large-light"][0][0]
    assert snap.light and snap.compressed and len(snap.payload) < len(snap.raw) // 2
    save(light)
    assert repo._digest_snapshot["large-light"][0][0] is snap
    assert repo.get_full_messages("large-light") == [{**msg, "_x_idx": 0}, *tail]
    light[0]["content"] += "已编辑"
    save(light)
    assert repo.get_full_messages("large-light")[0] == {**msg, "content": light[0]["content"], "_x_idx": 0}
    ordinary = {k: v for k, v in light[0].items() if k not in ("_x_ref", "_x_idx")}
    save([ordinary, *tail])
    assert repo.get_full_messages("large-light")[0] == ordinary


def test_large_complex_snapshot_detects_nested_changes(store):
    repo = store.session_repo
    items = [{"path": "src/example.py", "number": n} for n in range(1200)]
    msg = {"role": "tool", "content": "ok", "arguments": {"files": items}}
    record = {"session_id": "deep", "messages": [msg]}
    assert repo.save(record)
    snap = repo._digest_snapshot["deep"][0][0]
    assert isinstance(snap, session_repository._PackedSnapshot) and snap.compressed and not snap.light
    assert repo.save(record)
    assert repo._digest_snapshot["deep"][0][0] is snap
    items[1]["number"] = True
    assert repo.save(record)
    assert repo.get_full_messages("deep")[0]["arguments"]["files"][1]["number"] is True


def test_maintenance_deletes_multiple_batches_and_preserves_live_rows(store):
    logs = store._subagent_log_repo
    assert logs.save_task("current", "test", "当前任务")
    store._db.flush()
    with store._db.atomic_write() as conn:
        conn.executemany(
            'INSERT INTO "sub_agent_logs"(task_id,updated_at) VALUES(?,?)',
            [(f"expired-{i}", "2000-01-01") for i in range(300)],
        )
    store.schedule_subagent_cleanup(14)
    store._subagent_cleanup.join(5)
    assert not store._subagent_cleanup.is_alive()
    assert [row["task_id"] for row in logs.get_all_tasks(400)] == ["current"]


def test_cleanup_rechecks_an_expired_task_refreshed_after_scan(store, monkeypatch):
    logs = store._subagent_log_repo
    assert logs.save_task("refreshed", "test", "运行中")
    assert logs.save_task("expired", "test", "已过期")
    store._db.flush()
    with store._db.atomic_write() as conn:
        conn.execute("UPDATE sub_agent_logs SET updated_at='2000-01-01'")

    connect = sqlite3.connect
    refreshed = []

    def refresh_before_delete(sql):
        if sql.startswith("DELETE FROM"):
            with store._db.atomic_write() as writer:
                writer.execute("UPDATE sub_agent_logs SET updated_at='2099-01-01' WHERE task_id='refreshed'")
            refreshed.append(True)

    def traced_connect(*args, **kwargs):
        reader = connect(*args, **kwargs)
        reader.set_trace_callback(refresh_before_delete)
        return reader

    monkeypatch.setattr(sqlite3, "connect", traced_connect)
    SubAgentLogRepository.clean_database(store._db_path, threading.Event(), 14)
    assert refreshed == [True]
    assert [row["task_id"] for row in logs.get_all_tasks()] == ["refreshed"]


def test_background_cleanup_single_flight_and_shutdown(store, monkeypatch):
    started = threading.Event()
    calls = []

    def clean(path, stop, days):
        calls.append((path, stop, days))
        started.set()
        stop.wait(3)

    monkeypatch.setattr(SubAgentLogRepository, "clean_database", staticmethod(clean))
    store.schedule_subagent_cleanup(14)
    assert started.wait(2)
    store.schedule_subagent_cleanup(14)
    store.close()
    store._subagent_cleanup.join(2)
    assert not store._subagent_cleanup.is_alive()
    assert calls == [(store._db_path, store._maintenance_stop, 14)]


def test_ui_respects_storage_thread_contract():
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    for async_storage in (True, False):
        engine = SimpleNamespace(clear_old_subagent_tasks=Mock(return_value=0))
        if async_storage:
            engine.schedule_subagent_cleanup = Mock()
        window = SimpleNamespace(backend=SimpleNamespace(session_store=engine))
        OpenAIChatToolWindow._do_clean_subagent_logs(cast(OpenAIChatToolWindow, window))
        if async_storage:
            engine.schedule_subagent_cleanup.assert_called_once_with(14)
            engine.clear_old_subagent_tasks.assert_not_called()
        else:
            engine.clear_old_subagent_tasks.assert_called_once_with(14)
