"""通用运行时统计的轮次隔离、持久化和订阅边界。"""

from functools import partial
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from drifox_zero.capabilities.scope import CleanupStack

from plugins.runtime_bridge.services.metrics_archive import metrics_archive
from plugins.runtime_service.registries import agent_runtime_registry
from plugins.runtime_service.services.observations import Observations


def _begin(store, name="first", sid="private-session", tid="private-card", **options):
    driver = SimpleNamespace(id=name, label=name.title())
    return store.begin(driver, dict(session_id=sid, turn_id="execution", message_turn_id=tid, **options))


def test_active_request_only_appears_while_awaiting_model():
    turn = _begin(Observations(Mock()), temporary=True)
    assert "active_request" not in turn.snapshot()["context"]
    turn.request()
    assert turn.snapshot()["context"]["active_request"] == 1
    turn.reply({"usage": {"completion_tokens": 1}})
    turn.assistant({"text": "read"})
    turn.result(True)
    assert "active_request" not in turn.snapshot()["context"]
    turn.request()
    turn.request(retry=True)
    assert turn.snapshot()["context"]["active_request"] == 2
    turn.finish("cancelled")
    assert "active_request" not in turn.snapshot()["context"]


def test_stream_usage_is_cumulative_per_request_and_settled_once():
    store = Observations(Mock())
    turn = _begin(store, temporary=True)
    turn.request(30, 4096)
    turn.stream_usage({"prompt_tokens": 50, "completion_tokens": 12}, 700, 200)
    assert turn.snapshot()["context"]["output_tokens"] == 12
    usage = {"completion_tokens": 24, "prompt_tokens": 50}
    turn.stream_usage(usage, 1200, 200)
    turn.stream_usage(usage, 1200, 200)
    ctx = turn.snapshot()["context"]
    assert ctx["output_tokens"] == ctx["timed_tokens"] == 24 and ctx["generation_ms"] == 1000
    turn.reply(dict(usage=usage, elapsed_ms=1200, ttft_ms=200))
    turn.assistant({"text": "answer"})
    turn.request(80, 4096)
    ctx = turn.snapshot()["context"]
    assert ctx["output_tokens"] == 24 and ctx["request_output_tokens"] == 0
    assert ctx["measured_input_tokens"] == 50 and ctx["last_request_tokens"] == 80
    turn.stream_usage({"completion_tokens": 31}, 500, 100)
    turn.request(80, 4096, retry=True)
    ctx = turn.snapshot()["context"]
    assert ctx["sends"] == 2 and ctx["output_tokens"] == 24 and ctx["request_output_tokens"] == 0
    turn.stream_usage({"completion_tokens": 15}, 600, 100)
    turn.finish("cancelled")
    ctx = turn.snapshot()["context"]
    assert ctx["output_tokens"] == ctx["timed_tokens"] == 39 and ctx["generation_ms"] == 1500
    assert not ctx["output_is_estimate"]


def test_session_cost_includes_all_requests_and_survives_reload(tmp_path):
    archive = partial(metrics_archive, path=tmp_path / "metrics.sqlite3")
    store = Observations(archive)
    turn = _begin(store)
    for value in (0.25, 0.50):
        turn.request()
        usage = dict(prompt_tokens=30, completion_tokens=15, cost_usd=value)
        turn.stream_usage(dict(usage, cost_usd=0.01), 100, 50)
        turn.stream_usage(usage, 200, 50)
        turn.reply(dict(usage=usage))
        event = {"text": "a"}
        turn.assistant(event)
    assert event["turn_cost"] == dict(usd=0.75, estimated=True, partial=False)
    turn.finish("completed")
    store = Observations(archive)
    second = _begin(store, tid="second")
    second.request()
    second.stream_usage(dict(completion_tokens=10, cost_usd=0.125, cost_reported=True), 500, 300)
    assert store.session("private-session")["cost_usd"] == 0.875
    assert store.session("private-session", exclude_turn_id="second")["cost_usd"] == 0.75
    second.finish("cancelled")
    assert store.session("private-session")["cost_usd"] == 0.875


def test_turn_statistics_survive_runtime_switch_and_restart(tmp_path, monkeypatch):
    path = tmp_path / "metrics.sqlite3"
    archive = partial(metrics_archive, path=path)
    store = Observations(archive)
    first = _begin(store)
    first.request(110, 4096)
    first.reply(dict(usage={"completion_tokens": 15, "prompt_tokens": 123}, elapsed_ms=1200, ttft_ms=200))
    event = {"text": "private text"}
    first.assistant(event)
    assert event["usage"]["prompt_tokens"] == 123 and event["limit"] == 4096
    first.permission()
    first.result(False)
    first.request(167, 4096)
    ctx = store.metrics("private-session", "private-card")["context"]
    assert ctx["results_at_send"] == 1 and ctx["prior_output_tokens"] == 15
    assert ctx["last_request_tokens"] == 167 and ctx["timed_tokens"] == 15
    first.reply(dict(text="answer", usage={}, elapsed_ms=900, ttft_ms=400))
    first.assistant({"text": "answer", "usage": {"completion_tokens": 0}})
    first.finish("completed")
    first.finish("failed")
    second = _begin(store, "another", tid="second")
    second.assistant(dict(usage={"completion_tokens": 9}, text="private"))
    assert store.session("private-session")["running"] == 1
    second.finish("cancelled")
    monkeypatch.setattr(agent_runtime_registry, "_available", lambda: {})
    restored = Observations(archive)
    assert restored.metrics("private-session", "execution") is None
    assert restored.metrics("different", "private-card") is None
    row = restored.metrics("private-session", "private-card")
    assert row["runtime_id"] == "first" and row["status"] == "completed"
    assert row["context"]["generation_ms"] == 1500 and row["context"]["ttft_ms"] == 200
    assert row["context"]["output_tokens"] == 17 and row["context"]["output_is_estimate"]
    assert restored.describe("private-session", "second")["runtime_id"] == "another"
    assert (
        restored.session("private-session")
        == store.session("private-session")
        == {
            "runtime_ids": ["another", "first"],
            "turns": 2,
            "cost_usd": 0.0,
            "cost_is_estimate": False,
            "priced_requests": 0,
            "unpriced_requests": 3,
            "running": 0,
            "output_tokens": 26,
            "output_is_estimate": True,
            "sends": 3,
            "tools": 1,
            "failed_tools": 1,
            "approvals": 1,
        }
    )
    assert b"private" not in path.read_bytes() and b"answer" not in path.read_bytes()


def test_subscription_is_scoped_and_terminal_and_does_not_store_temporary_turns():
    archive = Mock()
    store = Observations(archive)
    scope = CleanupStack("reader")
    subscribe = store.subscription(None, SimpleNamespace(scope=scope))
    records = []
    stop = subscribe("private-session", "private-card", records.append)
    subscribe("private-session", "private-card", Mock(side_effect=RuntimeError))
    turn = _begin(store, temporary=True)
    other = _begin(store, sid="different", temporary=True)
    other.result(True)
    turn.request(100, 2048)
    turn.assistant({"text": "abcd", "reasoning": "abcd"})
    turn.finish("failed")
    assert len(records) == 4 and records[-1]["status"] == "failed"
    assert records[-1]["context"]["output_tokens"] == 2
    assert records[-1]["evidence"]["results"] == 0
    assert not store.listeners
    stop()
    records[-1]["context"].clear()
    assert store.metrics("private-session", "private-card")["context"]["output_tokens"] == 2
    subscribe("different", "private-card", records.append)
    scope.close()
    other.finish("cancelled")
    assert not store.listeners and len(records) == 4
    archive.assert_not_called()


def test_unindexed_history_only_exposes_numeric_projection_and_driver_identity(monkeypatch):
    reader = Mock(
        return_value=dict(
            status="completed",
            runtime_id="spoof",
            text="secret",
            context={"sends": 1, "output_tokens": "secret", "unknown": "secret"},
        )
    )
    drivers = {"custom": SimpleNamespace(id="custom", label="Custom", get_archived_turn_metrics=reader)}
    monkeypatch.setattr(agent_runtime_registry, "_available", lambda: drivers)
    store = Observations(lambda *args: {})
    row = store.metrics("session", "card")
    reader.assert_called_once_with("session", "card")
    assert row["runtime_id"] == "custom" and row["context"]["sends"] == 1
    assert "secret" not in str(row)
    with pytest.raises(ValueError):
        store.metrics("session", "")


def test_archive_unavailable_cannot_prevent_finish():
    store = Observations(Mock(side_effect=LookupError))
    _begin(store).finish("completed")
    assert store.describe("private-session", "private-card")["status"] == "completed"


def test_native_metrics_cannot_override_public_counts_or_runtime_identity():
    store = Observations(Mock())
    reader = Mock(
        return_value={
            "runtime_id": "wrong",
            "status": "failed",
            "permissions": {"requested": 99},
            "context": {"output_tokens": 23, "sends": 1},
            "evidence": {"results": 3},
        }
    )
    driver = SimpleNamespace(id="first", label="First", get_turn_metrics=reader)
    turn = store.begin(driver, dict(session_id="private-session", message_turn_id="private-card", temporary=True))
    turn.permission()
    turn.finish("completed")
    reader.assert_called_once_with("private-session", "private-card")
    row = store.metrics("private-session", "private-card")
    assert row["runtime_id"] == "first" and row["status"] == "completed"
    assert row["context"]["output_tokens"] == 23
    assert row["permissions"]["requested"] == 1 and row["evidence"]["results"] == 3
