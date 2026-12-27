"""合成任务和出口约束的本地测试。测试进程不连接任何模型。"""

import json
from types import SimpleNamespace
from unittest.mock import patch
from contextlib import nullcontext

import pytest

from benchmarks.harness.fox_live import CASES, EXTRA, MODEL, clean_request, fixture, upstream


@pytest.mark.parametrize("case", CASES + EXTRA)
@pytest.mark.parametrize("seed", [29, 73])
def test_fixtures_are_deterministic(case, seed):
    task, files, answer, expected, forbidden = fixture(case, seed)
    assert (task, files, answer, expected, forbidden) == fixture(case, seed)
    assert task and len(files) >= 3 and expected and answer.lstrip("-").isdecimal()
    assert not (forbidden & set(expected))


def test_stream_request_has_no_host_identity_or_private_tools():
    req = clean_request(
        {
            "messages": [
                {"role": "system", "content": "private"},
                {"role": "user", "content": "private"},
                {
                    "role": "assistant",
                    "content": "private",
                    "tool_calls": [{"id": "id", "function": {"name": "read", "arguments": "{}"}, "type": "function"}],
                },
                {"role": "tool", "tool_call_id": "unknown", "content": "private"},
                {"role": "tool", "tool_call_id": "id", "content": "code=1", "metadata": "private"},
            ],
            "tools": [{"function": {"name": "private"}}],
        },
        "public",
    )
    assert "private" not in json.dumps(req)
    assert req["messages"][-1]["content"] == "code=1"
    assert req["model"] == MODEL and req["model"].endswith("-free")
    assert [t["function"]["name"] for t in req["tools"]] == ["read", "edit", "write"]


def test_short_server_backoff_is_charged_and_bounded():
    row = {}
    attempts = iter([429, 429, 429, 200])

    def respond(*args, **kwargs):
        return nullcontext(SimpleNamespace(status_code=next(attempts), headers={"retry-after": "5"}))

    state = SimpleNamespace(client=SimpleNamespace(stream=respond), key="fake", sid="synthetic")
    with patch("benchmarks.harness.fox_live.time.sleep") as sleep, upstream(state, "{}", row) as response:
        assert response.status_code == 429
    assert sleep.call_count == 2 and row["http_429_wait_s"] == [5, 5]


def test_report_splits_retries_rejections_and_incomplete_pairs():
    from benchmarks.harness.fox_report import summarize

    def turn(seed, driver, **extra) -> dict:
        request = dict(input=11, output=7, model=MODEL, task_digest="same")
        row = dict(
            seed=seed,
            case="route",
            model=MODEL,
            runtime=driver,
            metered=True,
            files_ok=True,
            reply_ok=True,
            passed=True,
            requests=[request],
            elapsed_s=2.0,
        )
        return dict(row, **extra)

    rows = [turn(i, driver) for i in range(3) for driver in ("builtin", "fox-runtime")]
    rows[0]["elapsed_s"] = 1.0
    rows[2]["requests"][0]["http_429_wait_s"] = [5]
    rows[5].update(passed=False, calls=["denied"])
    rows.append(turn(0, "fox-runtime", metered=False, failure="http_429"))
    rows.append(turn(4, "builtin"))
    summary = summarize(rows)
    assert summary["paired"]["fox-runtime"]["passed"] == 2
    assert summary["paired"]["fox-runtime"]["results_ok"] == 3
    assert summary["both_passed"]["builtin"]["wait_s"] == 5
    clean = summary["both_passed_without_rate_limits"]["builtin"]
    assert clean["turns"] == clean["faster"] == 1
    assert clean["input"] == 11 and clean["output"] == 7
    assert summary["unpaired"] == [(0, "route", "fox-runtime", "http_429"), (4, "route", "builtin", "unmatched")]
    with pytest.raises(ValueError, match="duplicate"):
        summarize([*rows, rows[1]])
    for field in ("model", "task_digest", "input"):
        with pytest.raises(ValueError):
            summarize([rows[0], dict(rows[1], requests=[dict(rows[1]["requests"][0], **{field: None})])])
