"""对本次归档做离线检查。覆盖并发计时、状态交叉和反事实示例隔离。"""

import copy
import json

import pytest

from benchmarks.harness import long_diagnosis as diag


def test_overlapping_intervals_are_clipped_to_exit():
    row = {
        "elapsed_s": 9,
        "records": [
            {"start": 2, "end": 4},
            {"start": 1, "end": 6},
            {"start": 3, "end": 7},
            {"start": 8, "end": 11},
        ],
    }
    assert diag._busy_seconds(row) == 7


def test_prefix_ignores_initial_same_closed_and_future_leaders(monkeypatch):
    def replay(language, source, inputs):
        assert language == "js"
        assert len(inputs) == 1
        assert inputs[0]["now"] == 2
        assert [e[1] for e in inputs[0]["events"]] == [1, 2, 3]
        return [
            {
                "value": [
                    ["A", "a", "ready", "X", 1, 3, ""],
                    ["A", "b", "ready", "X", 1, 4, ""],
                    ["A", "c", "ready", "X", 1, 2, ""],
                    ["B", "d", "done", "Y", 1, 0, ""],
                ]
            }
        ]

    monkeypatch.setattr(diag, "execute", replay)
    events = [
        [2, 4, "A", "lead", "Y"],
        [0, 1, "A", "lead", "X"],
        [2, 3, "A", "lead", "X"],
        [1, 2, "B", "lead", "Y"],
        [3, 5, "A", "end", ""],
        [4, 6, "A", "lead", "Z"],
        [6, 7, "B", "lead", "Z"],
    ]
    report = diag.before_handover("", {"tests": [dict(now=5, events=events)]})
    assert report == dict(changes=1, states={"waiting": 1, "ready": 1})


def test_fox_snapshot_and_post_hoc_example_do_not_modify_the_score():
    fox = {r["case"]: r for r in diag.read_rows(diag.DATA) if r["client"] == "fox"}
    summary = diag.profile(list(fox.values()))
    assert (summary["main_calls"], summary["score"], summary["tokens"]) == (100, 158, 6027526)
    assert summary["outside_proxy_seconds"] == pytest.approx(18.8711, abs=0.001)
    source = fox["mail"]["rounds"][0]["source"]
    payload = json.loads(fox["regression"]["rounds"][-1]["source"])
    before = copy.deepcopy(payload)
    states = diag.before_handover(source, payload)["states"]
    assert "waiting" not in states and "done" not in states
    result = diag.fox_example(source, payload)
    assert payload == before
    assert (result["before"], result["after"], result["events"]) == (30, 32, 100)
    assert result["handover"]["states"]["waiting"] == result["handover"]["states"]["done"] == 1


def test_missing_detail_is_not_reported_as_zero():
    row = next(r for r in diag.read_rows(diag.DATA) if r["client"] == "fox")
    row["rounds"][0]["records"][0]["cached"] = None
    with pytest.raises(ValueError, match="缺少明细"):
        diag.profile([row])


def test_real_hook_pairs_exclude_unfinished_sessions_even_with_correct_files():
    rows = diag.read_rows(diag.DATA.with_name("fox-hook-check-20261228.jsonl"))
    report = diag.hook_pairs(rows)
    assert isinstance(report["complete_pairs"], list) and isinstance(report["excluded"], list)
    assert sorted(report["complete_pairs"]) == [("billing", 4), ("incident", 1)]
    assert sorted(report["excluded"]) == [("billing", 1), ("billing", 2), ("billing", 3)]
    assert report["base"] == dict(requests=15, tokens=220552, score=64, elapsed_s=305.9727)
    assert report["trial"] == dict(requests=20, tokens=318691, score=64, elapsed_s=176.3278)
