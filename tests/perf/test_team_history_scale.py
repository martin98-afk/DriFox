"""团队历史聚合的离线回放。多轮历史中每个会话都保存一份相同的成员快照。"""

import json
from statistics import median
from time import perf_counter_ns
from types import SimpleNamespace

import pytest

from plugins.session_storage import dependencies
from plugins.session_storage.utils.history_manager import HistoryManager


@pytest.mark.perf
@pytest.mark.parametrize(("members", "rounds"), [(8, 30), (64, 8), (256, 2)])
def test_team_history_scale(monkeypatch, members, rounds):
    monkeypatch.setattr(dependencies, "teams", lambda: SimpleNamespace(get_team_title_for_run_id=lambda _: "项目"))
    manager = HistoryManager.__new__(HistoryManager)
    monkeypatch.setattr(manager, "get_team_first_question", lambda _: "任务")
    snapshot = json.dumps([{"agent_name": f"agent{i}", "window_id": f"w{i}"} for i in range(members)])
    records = [
        {
            "session_id": f"s{step}-{i}",
            "agent_name": f"agent{i}",
            "team_run_id": "job",
            "team_members": snapshot,
            "last_time": f"{step:03d}",
            "preview": "历史",
            "message_count": 1,
        }
        for step in range(rounds)
        for i in range(members)
    ]
    samples = []
    for _ in range(6):
        start = perf_counter_ns()
        (row,) = manager._merge_team_lightweight(records)
        samples.append((perf_counter_ns() - start) / 1e6)
        assert row["message_count"] == len(records)
        assert row["member_count"] == len(row["members"]) == members
        assert [(m["session_id"], m["window_id"]) for m in row["members"]] == [
            (f"s{rounds - 1}-{i}", f"w{i}") for i in range(members)
        ]
    print(f"{members} members x {rounds} rounds: {median(samples[1:]):.3f} ms")
