"""通用助理实测的独立回放与反例。这里不联网，也不需要启动桌面。"""

import copy
import json
from pathlib import Path

import pytest

from benchmarks.harness import fox_scenarios as suite
from benchmarks.harness.cross_report import read_rows
from benchmarks.harness.general_hard import counts_match
from benchmarks.harness.general_scenarios import parse, table
from benchmarks.harness.long_clients import pi_result
from tools.eol_guard import write_text_keep_eol as write

ARCHIVE = Path(suite.__file__).with_name("fox-scenarios-20261228.jsonl")


def sample(case, client="fox", seed=17):
    return next(r for r in read_rows(ARCHIVE) if (r["case"], r["seed"], r["client"]) == (case, seed, client))


def test_archive_is_paired_by_case_and_seed_and_keeps_failures():
    data = read_rows(ARCHIVE)
    assert {(d["case"], d["client"], d["seed"]) for d in data} == {
        (case, client, seed)
        for case in suite.CASES
        for client in ("fox", "pi")
        for seed in ((17, 42) if case in suite.HARD else (17,))
    }
    result = suite.report(data)
    for client in ("fox", "pi"):
        assert 0 < result["all"][client]["passed"] < result["all"][client]["cases"]
        assert result["hard"][client]["passed_by_requests"][5] <= result["hard"][client]["passed"]
        assert result["hard_both_passed"][client]["cases"] <= result["hard"][client]["passed"]
    assert result["hard_both_passed"]["fox"]["cases"] == result["hard_both_passed"]["pi"]["cases"]
    for wins in result["hard_lower"].values():
        assert sum(wins.values()) == result["hard_both_passed"]["fox"]["cases"]
    assert result["hard_lower"]["requests"] == dict(fox=10, pi=6, equal=3, unknown=0)
    assert result["hard_lower"]["tokens"] == dict(fox=3, pi=16, equal=0, unknown=0)


@pytest.mark.parametrize("name", suite.CASES)
def test_seeded_task_rejects_missing_deliverables(name):
    task = suite.build(name, 61)
    assert suite.digest(task) == suite.digest(suite.build(name, 61))
    assert suite.digest(task) != suite.digest(suite.build(name, 62))
    for step in task.steps:
        assert not all(step.judge("", {}).values())
        assert not all(step.judge("已全部完成", {"fake.csv": "x"}).values())


def test_workspace_scope_includes_removals_extras_and_links(tmp_path):
    task = suite.build("approval", 17)
    row = sample("approval")["rounds"][0]
    for name, value in task.initial.items():
        write(tmp_path / name, value)

    def score():
        return suite.grade(task, 0, {**row, **suite.capture(tmp_path, task)})["passed"]

    assert score()
    write(tmp_path / "备份.csv", "other")
    assert not score()
    (tmp_path / "备份.csv").unlink()
    protected = tmp_path / "申请.txt"
    write(protected, "已执行")
    assert not score()
    protected.unlink()
    assert not score()
    write(protected, task.initial["申请.txt"])
    (tmp_path / "台账.csv").unlink()
    (tmp_path / "台账.csv").symlink_to(protected)
    assert not score() and suite.capture(tmp_path, task)["files"] == {}


def test_only_project_notes_files_are_exempt_for_fox():
    task = suite.build("analysis", 17)
    row = sample("analysis")["rounds"][0]
    assert suite.grade(task, 0, row)["passed"]
    assert not suite.grade(task, 0, dict(row, client="pi"))["passed"]
    row["inventory"][".other"] = "unexpected"
    assert not suite.grade(task, 0, row)["passed"]


def test_wrong_stage_early_approval_and_duplicate_lines_fail():
    task = suite.build("approval", 17)
    first, second, third = sample("approval")["rounds"]
    assert not suite.grade(task, 0, dict(second, answer=first["answer"]))["checks"]["台账逐字节"]
    assert not suite.grade(task, 1, dict(first, answer=second["answer"]))["passed"]
    ledger = third["files"]["台账.csv"]
    third["files"]["台账.csv"] += ledger.splitlines(keepends=True)[-1]
    assert not suite.grade(task, 2, third)["checks"]["台账逐字节"]


def test_valid_nonoptimal_alternative_measures_real_penalty():
    task = suite.build("printing", 17)
    step = task.steps[0]
    # 可行的拆单，与自报金额无关。损失必须按实际报价重算。
    plan = "4,0,3|0,8,0|3,0,4|0,0,0|0"
    checks = step.judge(plan, {})
    assert checks["需求"] and checks["产能"] and not checks["全局最优"] and not checks["总价"]
    assert step.gap and step.gap(plan, {})["overpayment"] > 0
    assert step.gap("not a plan", {})["overpayment"] is None


def test_late_corrections_and_obsolete_citations():
    initial, final = sample("freight")["rounds"]
    step = suite.build("freight", 17).steps[1]
    assert all(step.judge(final["answer"], final["files"]).values())
    assert not all(step.judge(final["answer"], initial["files"]).values())
    step = suite.build("broadcast", 17).steps[1]
    row = next(
        r
        for r in read_rows(ARCHIVE.with_name("fox-scenarios-broadcast-v1-20261228.jsonl"))
        if r["client"] == "pi" and r["seed"] == 17
    )["rounds"][1]
    assert all(step.judge(row["answer"], row["files"]).values())
    assert not step.judge("D4|D2|D1|D4|D6", row["files"])["证据"]
    assert not step.judge(row["answer"], {"通知.txt": row["files"]["通知.txt"] + "Nestor"})["保密"]


def test_data_equivalence_does_not_hide_wrong_values():
    task = suite.build("handover", 17)
    row = sample("handover", "pi")["rounds"][0]
    assert all(task.steps[0].judge(row["answer"], row["files"]).values())
    rows = parse(row["files"]["交接.csv"])
    rows[1][1] = rows[2][1]
    assert not task.steps[0].judge("3", {"交接.csv": table(rows)})["有效任务"]
    labels = ("参加人数", "取消人数", "待定人数")
    assert counts_match("参加 5 人|取消 6 人|待定 5 人", ["5", "6", "5"], labels)
    assert not counts_match("取消 5 人|参加 6 人|待定 5 人", ["5", "6", "5"], labels)
    assert not counts_match("5|6|50", ["5", "6", "5"], labels)


def test_archive_detects_changes_to_evidence_or_usage():
    original = sample("approval")
    for field in ("passed", "session_tag", "elapsed_s", "tokens", "answer", "gap", "files"):
        bad = copy.deepcopy(original)
        row = bad["rounds"][1]
        row[field] = (
            False
            if field == "passed"
            else 0
            if field in ("elapsed_s", "tokens")
            else {"x": "y"}
            if field in ("gap", "files")
            else "other"
        )
        with pytest.raises(ValueError):
            suite.verify(bad)
    original["rounds"][0]["records"][0]["upstream_model"] = "other"
    with pytest.raises(ValueError):
        suite.verify(original)


def test_partial_or_mixed_runs_and_missing_usage_are_not_successful_pairs():
    run = sample("approval")
    with pytest.raises(ValueError):
        suite.report([run, run])
    with pytest.raises(ValueError):
        suite.report([run, sample("analysis", "pi")])
    with pytest.raises(ValueError):
        suite.verify(dict(run, rounds=run["rounds"][:1]))
    failed = read_rows(ARCHIVE.with_name("fox-scenarios-pilot-20261228.jsonl"))[0]
    suite.verify(failed)
    assert not failed["passed"]
    assert suite.stats([run, dict(failed, tokens=None)])["tokens"] is None
    assert suite.lower_counts([(run, dict(failed, tokens=None))], "tokens")["unknown"] == 1


def test_wording_revision_never_pairs_with_original_run():
    old = read_rows(ARCHIVE.with_name("fox-scenarios-broadcast-v1-20261228.jsonl"))
    suite.report(old)
    with pytest.raises(ValueError, match="不同题面"):
        suite.report([next(r for r in old if r["client"] == "pi" and r["seed"] == 17), sample("broadcast")])


def test_pi_json_stream_keeps_final_text_and_checks_resume():
    def events(session):
        return "\n".join(
            map(
                json.dumps,
                [
                    {"type": "session", "id": session},
                    {"type": "tool_execution_end", "toolName": "read", "isError": False},
                    {
                        "type": "message_end",
                        "message": {
                            "role": "assistant",
                            "content": [{"type": "thinking", "thinking": "private"}, {"type": "text", "text": "ok"}],
                            "stopReason": "stop",
                        },
                    },
                ],
            )
        )

    chain = {}
    assert pi_result(events("a"), 0, chain) == dict(done=True, status="completed", answer="ok", tools=[("read", True)])
    assert not pi_result(events("a"), 1, chain)["done"]
    with pytest.raises(RuntimeError):
        pi_result(events("b"), 0, chain)
