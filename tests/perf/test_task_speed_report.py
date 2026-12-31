"""离线检查配对、验收口径与缺失计量，不创建模型连接。"""

import pytest

from benchmarks.harness.task_speed import CASES, fixture
from benchmarks.harness.task_speed_report import summarize


def row(version, case="lookup", **kwargs):
    before = version == "baseline"
    return {
        "case": case,
        "seed": 11,
        "model": "offline",
        "version": version,
        "passed": True,
        "without_plan_ok": True,
        "metered": True,
        "tokens": 100 if before else 50,
        "seconds": 10 if before else 4,
        "requests": [{}],
        "calls": [],
        "output_tokens": 15,
        **kwargs,
    }


def test_gate_requires_correct_completion_and_complete_metering_for_every_pair():
    base, optimized = row("baseline"), row("candidate")
    assert summarize([optimized, base])["offline"]["all_cases_met_targets"]
    for change in ({"seconds": 4.1}, {"tokens": 51}, {"passed": False}, {"metered": False}, {"seed": 18}):
        report = summarize([base, {**optimized, **change}])["offline"]
        assert not report["all_cases_met_targets"]


def test_a_failure_never_improves_the_completed_task_result():
    report = summarize(
        [
            row("baseline"),
            row("candidate"),
            row("candidate", "edit", seconds=0.1, passed=False),
            row("baseline", "edit"),
            row("candidate", "find", metered=False),
            row("baseline", "find"),
        ]
    )["offline"]
    assert report["strict_success"] == [3, 2]
    assert report["timed_attempts"]["pairs"] == 3
    assert report["timed_both_passed"]["pairs"] == 2
    assert report["measured_attempts"]["pairs"] == 2
    assert report["both_passed"]["pairs"] == 1
    assert report["both_passed"]["reduction_pct"]["seconds"] == 60.0
    assert report["both_without_plan"]["pairs"] == 2


def test_mixed_models_or_missing_pairs_cannot_pass():
    independent = summarize([row("candidate"), row("baseline", model="other")])
    assert len(independent) == 2
    assert all(r["measured_attempts"]["pairs"] == 0 for r in independent.values())
    with pytest.raises(ValueError):
        summarize([row("baseline")] * 2)
    with pytest.raises(ValueError):
        summarize([])


@pytest.mark.parametrize("case", CASES)
def test_fixtures_are_stable_across_versions(case):
    a = fixture(case, 7)
    assert a == fixture(case, 7)
    if case != "direct":
        assert a[1] != fixture(case, 8)[1]


def test_file_effects_are_separate_from_format_success_and_unchanged_inputs():
    records = [
        row(version, case, files_ok=case != "patch", passed=False, terminal="turn.completed")
        for version in ("baseline", "candidate")
        for case in ("edit", "lookup", "patch", "report")
    ]
    report = summarize(records)["offline"]
    assert report["verified_file_changes"]["pairs"] == 2
    assert report["both_passed"]["pairs"] == 0
    assert not report["all_cases_met_targets"]


@pytest.mark.parametrize("case", ["inventory", "route", "align"])
def test_prompt_cases_require_model_tool_choices(case):
    import json

    from plugins.runtime_bridge.execution.explicit_reads import requested_paths, requested_search

    prompt, inputs, answer, expected = fixture(case, 7)
    assert not requested_paths(prompt) and requested_search(prompt) is None
    if case == "inventory":
        assert answer == "/".join(inputs[f"{name}.txt"].strip().removeprefix("code=") for name in "abc")
    elif case == "route":
        selected = json.loads(inputs["router.json"])["default"]
        assert selected not in prompt and inputs[selected].strip() == f"build={answer}"
    else:
        assert f"timeout={answer}" in inputs["server.ini"].splitlines()
        assert expected == {"client.ini": inputs["client.ini"].replace("timeout=30", f"timeout={answer}")}
        rows = [row(version, case, files_ok=True, terminal="turn.completed") for version in ("baseline", "candidate")]
        assert summarize(rows)["offline"]["verified_file_changes"]["pairs"] == 1
