"""通过隔离进程回放两个主运行时。只断言行为，避免机器负载影响判定。"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.perf
def test_same_primary_conversation_and_saved_runtime_override(tmp_path):
    path = tmp_path / "sample.jsonl"
    process = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmarks.harness.agent_runtimes",
            "--repeats",
            "1",
            "--long-steps",
            "34",
            "--faults",
            "--out",
            str(path),
        ],
        cwd=Path(__file__).resolve().parents[2],
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
        text=True,
        capture_output=True,
        timeout=120,
    )
    assert process.returncode == 0, (process.stdout, process.stderr[-1500:])
    summary, *rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert summary == json.loads(process.stdout)
    assert len(rows) == summary["measured_turns"] == 14
    assert {row["start"]: row["resume"] for row in summary["cross_resume"]} == {
        "benchmark-reference": "fox-runtime",
        "fox-runtime": "benchmark-reference",
    }
    assert all(row["passed"] and row["tool_calls"] == 34 for row in summary["cross_resume"])
    assert all(r["injected_at"] == [8, 17, 25] for r in summary["cross_resume"])
    assert summary["paired"]["pairs"] == 7
    for driver in ("benchmark-reference", "fox-runtime"):
        trials = [r for r in rows if r["runtime"] == driver]
        assert len(trials) == 7
        assert sum(r["requests"] for r in trials) == 8
        assert sum(r["tools"] for r in trials) == 11
        assert all(0 < r["first_text_ms"] <= r["elapsed_ms"] for r in trials)
