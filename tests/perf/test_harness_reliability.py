"""显式运行的真实 CLI/Qt/SQLite 冒烟验收。更长的驻留档位由独立监督进程运行。"""

import pytest

from benchmarks.harness.local_model import Scenario, check_events, marker
from benchmarks.harness.reliability import CASES, run_case, summarize
from benchmarks.harness.resident import verify_history


@pytest.mark.perf_long
@pytest.mark.stress
@pytest.mark.parametrize("kind", CASES)
def test_loopback_harness(tmp_path, kind):
    result = run_case(kind, tmp_path, 80, 10)
    assert result["passed"], result


def test_resource_gate_tracks_rate_separately_from_short_term_delta():
    samples = [
        dict(elapsed_s=i, calls=i, threads=8, handles=20, latency_s=0.1, rss_mib=100 + i / 360)
        for i in range(0, 7201, 60)
    ]
    assert summarize(samples, 7200)["violations"] == ["rss_rate"]
    for row in samples[-40:]:
        row.update(threads=13, handles=29, rss_mib=300)
    assert set(summarize(samples, 7200)["violations"]) == {"threads", "handles", "rss_mib", "rss_rate"}
    assert summarize(samples[:10], 600)["rss_mib_per_hour"] is None


def test_reject_duplicate_terminal_and_missing_history():
    start = {"session_id": "s1", "type": "turn.started"}
    end = {"session_id": "s1", "type": "turn.completed", "content": "done-781"}
    with pytest.raises(AssertionError, match="终态"):
        check_events([start, end, end], Scenario("default", 0))
    with pytest.raises(AssertionError, match="落库"):
        verify_history([], 1)


def test_kill_rejects_recovered_ids_with_swapped_contents():
    scenario = Scenario("kill", 2)
    scenario.step, scenario.resume = 2, True
    messages = [
        {"role": "user", "content": "task-781"},
        {"role": "tool", "tool_call_id": "call_0", "content": marker(1)},
        {"role": "tool", "tool_call_id": "call_1", "content": marker(0)},
        {"role": "user", "content": "resume-781"},
    ]
    with pytest.raises(AssertionError, match="恢复后工具内容"):
        scenario.reply({"messages": messages})
    assert not scenario.recovered


def test_stall_rejects_internal_prompts_in_requests_and_storage():
    scenario = Scenario("stall", 10)
    scenario.step = 1
    messages = [
        {"role": "user", "_turn_steering": True, "content": "loop-policy"},
        {"role": "tool", "tool_call_id": "call_0", "content": marker(0), "success": True},
    ]
    with pytest.raises(AssertionError, match="纠偏提示"):
        scenario.reply({"messages": messages})
    with pytest.raises(AssertionError, match="纠偏提示"):
        verify_history(messages, 1, stall=True)
