"""子代理状态和并发回调只消费实际交付的结果。"""

from types import SimpleNamespace

import pytest

from tests.plugins.test_subagent_threads import manager, runtime, start, store  # noqa: F401


@pytest.mark.parametrize("with_result", [False, True])
def test_status_preserves_order_and_turn_without_loading_logs(manager, store, monkeypatch, with_result):
    start(store, "stream")
    tasks = manager._task_store
    store.event("stream", "progress", {"type": "progress", "content": "进度"})
    store.append_part("stream", "attempt", "content", "断流片段")
    assert store.finish("stream", "error", "断流")
    assert tasks.save("stream", "a", "task", error="断流", event_logs=True, session_id="session")
    assert tasks.save("legacy", "b", "task", "finished", "完成", logs=[{"content": "旧日志"}], session_id="s2")
    assert tasks.save("live", "c", "task", summary={"tool_call_count": 5}, session_id="s2")
    ids = ["legacy", "stream", "unknown", "live", "stream"]

    def read(with_log):
        return manager.get_tasks_status_with_details(ids, with_log=with_log, with_result=with_result).content["tasks"]

    full = read(True)
    assert [row["task_id"] for row in full] == ids
    assert [row["status"] for row in full] == ["finished", "error", "unknown", "running", "error"]
    assert full[0]["logs"] == [{"content": "旧日志"}]
    assert [log["content"] for log in full[1]["logs"]] == ["进度", "断流片段"]
    assert full[3]["tool_call_count"] == 5
    assert ("result" in full[0]) is with_result
    assert ("error" in full[1]) is with_result

    statements = []
    query = store.db.query

    def track(sql, params=()):
        statements.append(sql)
        return query(sql, params)

    monkeypatch.setattr(store.db, "query", track)
    monkeypatch.setattr(store, "partial_reply", lambda *_: pytest.fail("只查状态不应重建流式回复"))
    assert read(False) == [{k: v for k, v in row.items() if k != "logs"} for row in full]
    assert statements and all("logs" not in sql and "payload" not in sql and "*" not in sql for sql in statements)


def test_running_status_does_not_read_live_logs():
    manager = runtime.SubAgentManager(None, None, None)
    manager._running_tasks["live"] = SimpleNamespace(
        get_summary=lambda: {"agent_name": "a", "tool_call_count": 7},
        isFinished=lambda: False,
        get_logs=lambda: pytest.fail("只查状态不应复制运行日志"),
    )
    row = manager.get_tasks_status_with_details(["live"]).content["tasks"][0]
    assert row["agent"] == "a" and row["tool_call_count"] == 7


def test_status_without_result_does_not_consume_first_query():
    manager = runtime.SubAgentManager(None, None, None)
    manager._finished_tasks["done"] = {"session_id": "s", "result": "完整结果"}

    def read(**kwargs):
        return manager.get_all_active_tasks_with_details(session_id="s", **kwargs).content["tasks"][0]

    assert "result" not in read(with_result=False)
    assert read()["result"] == "完整结果"
    assert read()["_already_queried"] is True


def test_long_parallel_batch_ignores_late_completion_after_archive_rollover():
    manager = runtime.SubAgentManager(None, None, None)
    manager._batch_total = 1025
    manager._batch_task_ids = {"pending"}
    delivered = []
    manager._dispatch_result_injection = lambda tid, *a, **kw: delivered.append(tid)
    for n in range(1024):
        tid = f"completed-{n}"
        manager._batch_task_ids.add(tid)
        manager._finished_tasks[tid] = {"session_id": "s"}
        manager._on_executor_finished(tid, "done")
    assert len(delivered) == 1024
    for tid in tuple(delivered):
        manager._on_executor_finished(tid, "迟到")
    assert len(delivered) == 1024
    assert manager._batch_task_ids == {"pending"}
    assert manager._batch_completed == 1024


def test_archived_ids_bounded_on_history_replay():
    manager = runtime.SubAgentManager(None, None, None)
    manager._task_store = SimpleNamespace(get=lambda tid: {"task_id": tid, "status": "finished"})
    manager._archived_frozen.clear()
    try:
        for i in range(2048):
            assert manager.get_task_logs(f"old-{i}")["found"]
        assert "old-2047" in manager._archived_frozen
        assert len(manager._archived_frozen) <= 512
    finally:
        manager._archived_frozen.clear()


def test_large_statuses_are_streamed_and_legacy_results_preserved(manager, store, monkeypatch):
    tasks = manager._task_store
    long_text = "长结果" * 10000
    assert tasks.save("a", "worker", "task", "finished", long_text, summary={"result": long_text})
    assert tasks.save("b", "worker", "task", "finished", summary={"result": long_text})
    assert tasks.save("c", "worker", "task", "finished", "short")
    batches = []
    query = store.db.query

    def track(sql, params=()):
        rows = query(sql, params)
        batches.append([row["task_id"] for row in rows])
        return rows

    monkeypatch.setattr(store.db, "query", track)
    result = manager.get_tasks_status_with_details(["a", "b", "c"]).content["tasks"]
    assert result[0]["result"] == result[1]["result"]
    assert result[0]["result"].startswith(long_text[: 16 * 1024])
    assert "30000" in result[0]["result"] and result[2]["result"] == "short"
    assert all(len(batch) == 1 for batch in batches)


def test_status_snapshot_survives_parallel_completion():
    manager = runtime.SubAgentManager(None, None, None)

    def complete_other():
        manager._running_tasks.pop("second", None)
        manager._finished_tasks["second"] = {"session_id": "s", "result": "ok"}
        return {"agent_name": "a"}

    for tid in ("first", "second"):
        manager._running_tasks[tid] = SimpleNamespace(
            _task_session_id="s",
            get_summary=complete_other if tid == "first" else lambda: {"agent_name": "b"},
            isRunning=lambda: True,
        )
    for _ in range(2):
        rows = manager.get_all_active_tasks_with_details(session_id="s").content["tasks"]
        assert sorted(row["task_id"] for row in rows) == ["first", "second"]


def test_completed_during_poll_cannot_remove_another_task_twice():
    manager = runtime.SubAgentManager(None, None, None)

    def complete_other():
        manager._running_tasks.pop("second")
        return False

    manager._running_tasks["first"] = SimpleNamespace(isFinished=complete_other)
    manager._running_tasks["second"] = SimpleNamespace(isFinished=lambda: True)
    assert manager.get_finished_tasks() == []
    assert manager.get_running_tasks() == ["first"]


def test_status_archive_reads_executor_logs_once(manager, store):
    start(store, "just-finished")
    logs = [{"type": "progress", "content": "done"}]
    store.event("just-finished", "progress", logs[0])
    assert store.finish_if_drained("just-finished", "完成")
    reads = []
    manager._running_tasks["just-finished"] = SimpleNamespace(
        agent_name="worker",
        task_description="task",
        _task_session_id="session",
        isFinished=lambda: True,
        get_summary=lambda: {"agent_name": "worker", "tool_call_count": 1},
        get_logs=lambda: reads.append(True) or logs,
        last_result="完成",
        execution_error="",
        start_time=0,
        tool_call_count=1,
    )
    row = manager.get_tasks_status_with_details(["just-finished"]).content["tasks"][0]
    assert row["status"] == "finished" and row["result"] == "完成"
    assert manager.get_task_logs("just-finished")["logs"] == logs
    assert len(reads) == 1
