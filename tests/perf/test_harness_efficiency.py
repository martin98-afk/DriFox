"""隔离的整轮回放。按模型请求数和输出判定，避免 CPU 负载改变通过条件。"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.perf
@pytest.mark.parametrize(
    "case,expected_calls,rounds",
    [
        ("answer", [], 1),
        ("read", ["read"], 1),
        ("parallel", ["read"] * 3, 1),
        ("search", ["grep"], 1),
        ("edit", ["read", "edit"], 2),
    ],
)
def test_efficiency_replay(case, expected_calls, rounds):
    env = {k: v for k, v in os.environ.items() if not k.startswith("ANTHROPIC_")}
    process = subprocess.run(
        [sys.executable, "-m", "benchmarks.harness.efficiency", case],
        cwd=Path(__file__).resolve().parents[2],
        env={**env, "QT_QPA_PLATFORM": "offscreen"},
        text=True,
        capture_output=True,
        timeout=90,
    )
    assert process.returncode == 0, (process.stdout, process.stderr[-1000:])
    row = json.loads(process.stdout)
    assert row["passed"] and row["case"] == case and row["model"] == "replay"
    assert row["strict_passed"] and row["files_ok"] and row["evidence_ok"]
    assert row["tokens"] is None
    assert row["calls"] == expected_calls
    assert len(row["rounds"]) == rounds
    assert row["cleanup_before_answer"] == (case == "edit")


def test_shipping_task_requires_actual_threshold_outside_plan():
    from benchmarks.harness.task_speed import fixture, reply_matches

    _, files, answer, expected = fixture("shipping", 19)
    assert f"FREE_SHIPPING = {answer}" in files["shipping.py"]
    assert files["shipping.py"].replace(" > ", " >= ") == expected["shipping.py"]
    assert reply_matches("shipping", f"满 **{answer}** 元免运费。", answer)
    assert not reply_matches("shipping", f"<plan>检查 {answer}</plan>收到", answer)
    assert not reply_matches("shipping", f"<ask>是否调整到 {answer} 元？</ask>", answer)
    assert not reply_matches("shipping", f"门槛为 1{answer} 元。", answer)
    assert not reply_matches("shipping", f"门槛为 {answer}.5 元。", answer)
    assert not reply_matches("edit", "OK。", "OK")
