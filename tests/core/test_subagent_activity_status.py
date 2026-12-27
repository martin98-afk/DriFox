"""Subagent activity phases remain observable during quiet provider intervals."""

from __future__ import annotations

from types import SimpleNamespace

import plugins.conversation_engine.core.workers.subagent_worker as worker_module
from plugins.conversation_engine.core.workers.subagent_worker import SubAgentExecutor


def test_stream_activity_is_reported_once_per_phase_transition() -> None:
    worker = SubAgentExecutor("task-1", "explore", "inspect", {}, agent_manager=None)
    updates = []
    worker.activity_updated.connect(lambda task_id, phase, detail: updates.append((task_id, phase, detail)))

    worker._set_activity("waiting_model", "等待模型响应")
    worker._aggregate_events(
        [
            SimpleNamespace(type="content_delta", text="a", tool_call_id="", index=-1, usage=None),
            SimpleNamespace(type="content_delta", text="b", tool_call_id="", index=-1, usage=None),
        ]
    )

    assert updates == [
        ("task-1", "waiting_model", "等待模型响应"),
        ("task-1", "generating", "模型正在输出"),
    ]


def test_repeated_activity_phase_refreshes_watchdog_time(monkeypatch) -> None:
    worker = SubAgentExecutor("task-2", "explore", "inspect", {}, agent_manager=None)
    worker._set_activity("generating", "模型正在输出")
    previous = worker.get_last_activity_time()
    monkeypatch.setattr(worker_module.time, "time", lambda: previous + 1)

    worker._set_activity("generating", "模型正在输出")

    assert worker.get_last_activity_time() == previous + 1
