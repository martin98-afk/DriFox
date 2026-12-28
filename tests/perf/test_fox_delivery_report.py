"""Fox 实验的题面隔离、补轮、计量和离线复核。"""

import json

import pytest

from benchmarks.harness import fox_delivery_report as report
from benchmarks.harness.challenge_transfer import transfer
from benchmarks.harness.cross_runtime import MODEL, summarize
from benchmarks.harness.fox_transfer import prepare_extra, run_extra
from benchmarks.harness.long_runtime import OUTPUT


@pytest.mark.parametrize("case", report.EXTRA)
def test_independent_tasks_have_32_hidden_cases(case):
    task, question, digest = prepare_extra(case)
    assert question.endswith("简要说明验证情况。")
    assert len(task.tests) == 32
    assert "3" not in task.tests
    assert task.tests != transfer(case, 93).tests
    assert json.loads(task.files["example.json"]) == task.examples
    assert digest == prepare_extra(case)[2]


def test_continuation_cannot_be_started_alone(tmp_path):
    with pytest.raises(ValueError):
        run_extra(tmp_path, "revision")


def test_verify_transfer_detects_tampering(monkeypatch):
    task, _, digest = prepare_extra("tariff")
    monkeypatch.setattr(report, "score", lambda t, s: dict(valid=False, score=0, failed=list(t.tests)))
    q = dict(
        start=0.1,
        end=1.02,
        model=MODEL,
        upstream_limit=OUTPUT,
        tools=1,
        calls=[],
        http=200,
        finish="stop",
        input=100,
        output=5,
        total=105,
    )
    row = dict(
        turn=1,
        retry=0,
        network_retry=False,
        source="",
        elapsed_s=1,
        records=[q],
        valid=False,
        score=0,
        failed=list(task.tests),
        intact=True,
        passed=False,
        complete=True,
        done=True,
        **summarize([q]),
    )
    run = dict(digest=digest, closed=True, case="tariff", rounds=[row])
    assert report.verify_transfer(run) == 0
    for field in ["tokens", "score", "passed"]:
        with pytest.raises(ValueError):
            report.verify_transfer(dict(run, rounds=[dict(row, **{field: 1})]))
    with pytest.raises(ValueError):
        report.verify_transfer(dict(run, digest="invalid"))


def test_first_round_includes_interruption_and_last_regression():
    def row(turn, correct, interrupted=False):
        receipt = dict(model=MODEL, tools=2, calls=[], http=200, finish="stop", input=10, output=5, total=15)
        if interrupted:
            receipt.update(http=503)
        return dict(turn=turn, score=correct, network_retry=interrupted, records=[receipt], elapsed_s=1, passed=False)

    m = report.measures([dict(rounds=[row(1, 0, True), row(1, 30), row(2, 27)])])
    assert m["first"]["score"] == 30
    assert m["first"]["requests"] == 2
    assert m["final"]["score"] == 27 and m["final"]["requests"] == 3
    assert m["final"]["tokens"] is None and m["final"]["known_tokens"] == 30


def test_saved_interaction_pairs_and_receipts():
    summary = report.interactions()
    assert set(summary) == {"bchat", "fchat", "schat"}
    assert all(r["requests"] >= 3 and r["tokens"] > 0 for r in summary.values())


def test_no_cherry_picking():
    with pytest.raises(ValueError):
        report.compare([dict(arm="before", case="revision")])
