"""Frontend-neutral scoped presentation: live replay, persisted rows and exact task ownership."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tests.plugins.test_subagent_threads import manager, runtime, start, store  # noqa: F401


@pytest.fixture
def scoped(manager):
    manager._parent_session = SimpleNamespace(owns=lambda sid: sid == "session")
    return manager


def test_snapshot_merges_active_and_completed_without_reading_logs(scoped, store, monkeypatch):
    start(store, "done")
    assert store.finish("done", "finished", "ok")
    tasks = scoped._task_store
    assert tasks.save("done", "explore", "question", "finished", "ok", session_id="session")
    assert tasks.save("foreign", "other", "other-task", "finished", "private", session_id="other")
    # The live task may already exist in the durable task index; dedupe in favor of its live snapshot.
    assert tasks.save("live", "build", "task", session_id="session")
    scoped._running_tasks["live"] = SimpleNamespace(
        _task_session_id="session", agent_name="build", task_description="task",
        start_time=12.0, isFinished=lambda: False,
        get_summary=lambda: {"tool_call_count": 3, "context_usage": "32K tokens"},
    )
    scoped._running_tasks["other-live"] = SimpleNamespace(
        _task_session_id="other", isFinished=lambda: False,
        get_summary=lambda: pytest.fail("foreign executor inspected"),
    )
    scoped._task_thread_ids["live"] = "thread-live"
    monkeypatch.setattr(tasks, "_row_to_task", lambda *_: pytest.fail("snapshot read full logs"))
    snapshot = scoped.presentation("snapshot", "session")
    assert snapshot["session_id"] == "session"
    by_task = {row["task_id"]: row for row in snapshot["tasks"]}
    assert list(by_task) == ["live", "done"]
    assert by_task["live"] == scoped.task_snapshot("live", progress=True)["presentation"]
    assert by_task["live"]["thread_id"] == "thread-live"
    assert by_task["live"]["tool_count"] == 3
    assert by_task["done"]["thread_id"] == "first"
    assert by_task["done"]["status"] == "finished"


def test_logs_authorizes_session_before_read_and_filters_task_at_database(scoped, store, monkeypatch):
    tasks = scoped._task_store
    assert tasks.save("mine", "build", "task", "finished", "ok", logs=[{"content": "ok"}], session_id="session")
    assert tasks.save("foreign", "other", "other-task", "finished", "private", session_id="other")
    calls = []
    row_to_task = tasks._row_to_task

    def read(row):
        calls.append(row["task_id"])
        return row_to_task(row)

    monkeypatch.setattr(tasks, "_row_to_task", read)
    with pytest.raises(PermissionError):
        scoped.presentation("logs", "other", "foreign")
    assert scoped.presentation("logs", "session", "foreign")["found"] is False
    assert calls == []
    mine = scoped.presentation("logs", "session", "mine")
    assert mine["found"] and mine["session_id"] == "session" and mine["logs"] == [{"content": "ok"}]
    assert calls == ["mine"]


def test_stop_never_uses_another_tasks_identity(scoped, monkeypatch):
    scoped._running_tasks["mine"] = SimpleNamespace(_task_session_id="session")
    scoped._running_tasks["foreign"] = SimpleNamespace(_task_session_id="other")
    stop = Mock(return_value={"presentation": {"task_id": "mine", "session_id": "session"}})
    monkeypatch.setattr(scoped, "stop_task", stop)
    with pytest.raises(PermissionError):
        scoped.presentation("stop", "other", "foreign")
    with pytest.raises(PermissionError):
        scoped.presentation("stop", "session", "foreign")
    assert scoped.presentation("stop", "session", "stale") == {"accepted": False}
    stop.assert_not_called()
    assert scoped.presentation("stop", "session", "mine")["accepted"]
    stop.assert_called_once_with("mine")


def test_unbound_or_empty_session_and_unknown_operation_denied(manager):
    with pytest.raises(PermissionError):
        manager.presentation("snapshot", "session")
    manager._parent_session = SimpleNamespace(owns=lambda sid: True)
    with pytest.raises(PermissionError):
        manager.presentation("snapshot", "")
    with pytest.raises(ValueError):
        manager.presentation("execute_task", "session")
    with pytest.raises(ValueError):
        manager.presentation("snapshot", "session", "task")
