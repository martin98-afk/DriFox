"""进阶题的独立验算、投递性、时序与隔离检查。无需联网或真实账号。"""

import json
from pathlib import Path

import pytest

from benchmarks.harness import mode_scope
from benchmarks.harness.challenge_incident import diagnose, possibilities
from benchmarks.harness.challenge_release import solve_release
from benchmarks.harness.challenge_suite import LABELS, PATHS, make, same, schedule
from benchmarks.harness.mode_box import execute
from benchmarks.harness.team_modes import _outcome
from tools.eol_guard import write_text_keep_eol as write

REFERENCES = Path(__file__).parent / "fixtures/modes"


def reference(name):
    return (REFERENCES / (name + (".sql" if name == "billing" else ".js"))).read_text(encoding="utf-8")


@pytest.mark.parametrize("seed", [1, 2])
@pytest.mark.parametrize("name", LABELS)
def test_independent_implementations_match_every_hidden_case(name, seed):
    task = make(name, seed)
    source = reference(name)
    if name == "incident":
        data = task.examples[0]["input"]
        assert len(possibilities(data)) == {1: 57, 2: 29}[seed]
        answer = execute("js", source, [data])[0]["value"]
        assert answer == diagnose(data)
        source = json.dumps(answer)
    else:
        samples = execute(task.language, source, [sample["input"] for sample in task.examples])
        assert all(same(got["value"], sample["expected"]) for sample, got in zip(task.examples, samples, strict=True))
    checks = task.grade(source)
    assert len(checks) == 32 and all(checks.values())
    assert sum(task.grade("").values()) == 0


def test_disjoint_data_and_order():
    schedule_rows = list(schedule())
    assert len(set(schedule_rows)) == len(schedule_rows) == 32
    assert [r[1:] for r in schedule_rows[:16]] == [r[1:] for r in reversed(schedule_rows[16:])]
    for i in range(4):
        assert {mode for _, _, mode in schedule_rows[i:16:4]} == set(PATHS)
    for seed, topic, _ in schedule_rows[:16:4]:
        task = make(topic, seed)
        assert len({task.prompt(m).split("\n", 1)[1] for m in PATHS}) == 1
        assert task.artifact not in task.files
        assert "tests" not in task.public
        if topic != "incident":
            assert len(task.tests) == 32
            assert not any(inp == ex["input"] for inp, _ in task.tests.values() for ex in task.examples)
        else:
            assert not any(ex["expected"] for ex in task.examples)


@pytest.mark.parametrize(
    ("name", "old", "bug"),
    [
        ("mail", 'if(e[2]==="held")release(e,t)', "if(live(e))release(e,t)"),
        ("billing", "AND r.eff<f.closes", "AND r.eff<=f.closes"),
        ("release", "r.peak<=peak&&!less(cost,r.cost)", "(r.peak<peak || (r.peak===peak&&!less(cost,r.cost)))"),
    ],
)
def test_examples_cannot_replace_hidden_checks(name, old, bug):
    task = make(name, 1)
    original = reference(name)
    assert old in original
    mutated = original.replace(old, bug)
    public = execute(task.language, mutated, [ex["input"] for ex in task.examples])
    assert all(got["value"] == ex["expected"] for ex, got in zip(task.examples, public, strict=True))
    assert 0 < sum(task.grade(mutated).values()) < 32


def test_cutoff_terminal_and_multiple_versions():
    task = make("mail", 1)
    for k, (cfg, answer) in task.tests.items():
        if k.startswith("跨代确认-1"):
            assert answer == [["R", "m", "done", "A", 1, 0, ""]]
        elif k.startswith("租约时钟-1"):
            assert answer == [["R", "m", "ready", "A", 1, cfg["now"] + 2, ""]]
    billing = make("billing", 1)
    assert billing.examples[0]["expected"] == [[1, 0, 0, 0, 0], [1, 1, 2, 81, 4], [1, 2, 1, 51, 4]]
    rel = make("release", 1)
    for i in range(1, 5):
        _, expected = rel.tests[f"前缀反转-{i}"]
        assert expected[1] == 2 + i
    invalid = rel.tests["边界与死路-2"][0]
    assert solve_release(invalid) is None


def test_exact_lengths_and_typed_values():
    assert not same([True, False], [1, 0])
    assert not same({"x": 1, "comment": "1"}, {"x": 1})
    assert not same([[0, 1]], [[0, 1, 2]])
    assert not same("5", 5)
    assert same([5.0], [5])
    task = make("incident", 1)
    answer = diagnose(task.examples[0]["input"])
    answer["T1"][0].reverse()
    assert sum(task.grade(json.dumps(answer)).values()) == 31
    assert not any(task.grade("[]").values())


def test_no_host_objects_persistent_state_or_database_writes():
    probe = "function solve(x){globalThis.i=(globalThis.i||0)+1;return [typeof require,typeof std,typeof process,typeof fetch,i,x]}"
    outputs = execute("js", probe, [1, 2])
    assert outputs == [{"value": ["undefined"] * 4 + [1, k]} for k in (1, 2)]
    assert "error" in execute("js", "function solve(x){throw new Error('test')}", [1])[0]
    for sql in (
        "CREATE TABLE d(n);",
        "DELETE FROM t",
        "SELECT 1; SELECT 2",
        "PRAGMA database_list",
        "ATTACH ':memory:' AS b",
        "SELECT load_extension('sqlite')",
    ):
        assert "error" in execute("sql", sql, ["CREATE TABLE t(id)"])[0]


def test_public_feedback_is_confined_to_declared_project(tmp_path, monkeypatch):
    from benchmarks.harness import mode_box
    import sys

    monkeypatch.setitem(sys.modules, "tools.mode_box", mode_box)
    monkeypatch.setattr(mode_scope, "__file__", str(tmp_path / "plugins/system-hooks/hooks/mode_scope.py"))
    wd = tmp_path / "data/workspaces/默认项目"
    wd.mkdir(parents=True)
    (tmp_path / "attempts").mkdir()
    (tmp_path / "events").mkdir()
    task = make("incident", 1)
    write(tmp_path / "public.json", json.dumps(task.public))
    write(tmp_path / "case.json", json.dumps(dict(challenge=True, inputs=list(task.files), artifact=task.artifact)))

    def allowed(tool, name):
        return not mode_scope.hook("PreToolUse", dict(tool_name_native=tool, tool_input={"path": name}))

    assert allowed("write", "scratch.js") and allowed("read", "checks.json")
    assert not allowed("read", "../checks.json") and not allowed("write", "checks.json")
    assert (
        not allowed("write", "packets.json") and not allowed("write", "other.js") and not allowed("bash", "scratch.js")
    )
    write(wd / "scratch.js", "function solve(data){return data.tickets.length}")
    mode_scope.hook(
        "PostToolUse", dict(tool_name_native="write", tool_input={"path": "scratch.js"}, result_success=True)
    )
    assert json.loads((wd / "checks.json").read_bytes()) == {"value": 8}
    assert len(list((tmp_path / "attempts").glob("*.json"))) == 1
    write(wd / "solution.json", '{"T1":null}')
    mode_scope.hook(
        "PostToolUse", dict(tool_name_native="write", tool_input={"path": "solution.json"}, result_success=True)
    )
    assert json.loads((wd / "checks.json").read_bytes()) == {"fields": ["T1"], "valid_json": True}


def test_good_file_alone_never_confirms_dispatch():
    task = make("incident", 2)
    result: dict = dict(parent="q", tasks=[], members={}, sub_finished=[], stop="idle")
    calls = [dict(follow_up=False, status=200, model="hy4flash-free")]
    data = dict(output=json.dumps(diagnose(task.examples[0]["input"])), inputs_preserved=True)
    reads = [dict(tool="read", file="trace.md", session="q", sub=False, ok=True)]

    def score(mode):
        return _outcome(mode, task.name, data, result, reads, calls, challenge=task)

    assert score("single")["passed"]
    for mode in ("subagents", "threads", "team"):
        report = score(mode)
        assert not report["mode_ok"] and not report["passed"] and report["score"] == 32
    result.update(stop="timeout")
    assert not score("single")["passed"]
    result.update(stop="idle", approvals=1)
    assert not score("single")["passed"]


def test_full_coverage_fits_budget_and_is_not_in_live_cases():
    from benchmarks.harness.challenge_regression import FAULTS, inspect_tests, altered
    from benchmarks.harness.challenge_mail import replay
    from benchmarks.harness.challenge_suite import series

    task = make("regression", 1)
    witness = (REFERENCES / "regression.jsonl").read_text()
    report = inspect_tests(json.loads(witness))
    assert report.clean and report.spent == 69 and len(report.valid) == 11
    assert len(FAULTS) == 32 and all(report.hits.values())
    assert task.validate is not None and task.validate(witness)
    assert sum(task.grade(witness).values()) == 32
    assert sum(task.grade(task.files["example.json"]).values()) < 10
    assert all(witness.strip() not in body for body in task.files.values())
    for seed in [1, 2]:
        for cfg, _ in make("mail", seed).tests.values():
            assert replay(cfg) == altered(cfg, None)
    assert len(list(series())) == 40 and list(series(2, "core")) == list(schedule())
    assert len(list(series(2, "regression"))) == 8


def test_separate_generated_coverage_and_invalid_rows():
    from benchmarks.harness.challenge_regression import inspect_tests

    task = make("regression", 1)
    payload = json.loads((REFERENCES / "regression.jsonl").read_text())
    payload["tests"].extend(
        [{"events": [[]]}, {"now": 3, "events": [[1, 2, "a", "new", "x"], [2, 2, "a", "new", "y"]]}]
    )
    report = inspect_tests(payload)
    assert report.invalid == [12, 13] and not report.clean
    assert all(report.hits.values())
    assert task.validate is not None and not task.validate(json.dumps(payload))
    assert not task.validate("[]") and not task.validate("{}")
    blocked = {"tests": [{"now": 10, "events": [[k, k, "x", "lead", "a"] for k in range(14)]}] * 12}
    limited = inspect_tests(blocked)
    assert limited.spent == 98 and len(limited.valid) == 7 and len(limited.invalid) == 5
    assert not any(limited.hits.values())


def test_optional_meter_and_capture_before_validation(tmp_path, monkeypatch):
    from benchmarks.harness import team_modes

    def fake_setup(*, artifacts, scenario, **kwargs):
        # 保存已结束的测量后，模拟事后界面切换异常。
        from contextlib import ExitStack

        root = tmp_path / "staging"
        (root / "tools").mkdir(parents=True)
        (root / "plugins/system-hooks/hooks").mkdir(parents=True)
        write(root / "plugins/system-hooks/hooks/hooks.json", '{"hooks":{}}')
        with ExitStack() as stack:
            stack.enter_context(scenario(Path.cwd(), root))
            write(
                root / "measured.json",
                json.dumps(dict(stop="idle", elapsed=3, parent="s", sub_finished=[], tasks=[], members=[])),
            )
        raise AssertionError("post-run UI")

    monkeypatch.setattr(team_modes, "verify", fake_setup)
    data = team_modes.run("single", "mail", tmp_path / "out", {}, challenge=make("mail", 1))
    assert not data["ui_ok"] and data["ui_error"] and data["elapsed"] == 3 and not data["passed"]


@pytest.mark.parametrize("name", ["mail", "release", "billing"])
def test_secondary_stress_has_identical_new_inputs_for_both_rounds(name):
    from benchmarks.harness.challenge_stress import stress_case, grade_stress

    checks = grade_stress(name, reference(name))
    assert len(checks) == 64 and all(checks.values())
    for seed in [1, 2]:
        seen = {json.dumps(inp, sort_keys=True) for inp, _ in make(name, seed).tests.values()}
        assert not any(json.dumps(inp, sort_keys=True) in seen for inp, _ in stress_case(name).values())


def test_independent_worker_overwrite_and_post_hoc_timing():
    from benchmarks.harness.challenge_evidence import _versions, at_limit

    task = make("incident", 1)
    final = json.dumps(diagnose(task.examples[0]["input"]))
    record = dict(
        start=1000,
        attempts=[
            dict(time=1010, file="scratch.js", output="not the artifact"),
            dict(time=1040, file="solution.json", output="{}"),
            dict(time=1150, file="solution.json", output=final),
            dict(time=1180, file="solution.json", output=final),
        ],
        output=final,
    )

    def event(at, actor, tool="write"):
        return dict(at=at, file="solution.json", actor=actor, tool=tool, ok=True)

    logs = [event(40, "A"), event(150, "B"), event(159, "A", "read"), event(180, "A")]
    versions = _versions(task, 1, record, logs)
    assert [v["other_writer_no_read"] for v in versions] == [False, True, False]
    assert [v["changed"] for v in versions] == [True, True, False]
    assert [at_limit(dict(versions=versions), n) for n in (30, 120, 150, 180)] == [0, 0, 32, 32]
    with pytest.raises(ValueError):
        _versions(task, 1, record, logs[:-1])


def test_summary_retains_failed_groups_and_never_averages_a_partial_token_total():
    from benchmarks.harness.challenge_evidence import describe

    rows = [
        dict(
            mode=mode,
            seed=seed,
            case="release",
            score=32 if ok else 18,
            first_score=26,
            elapsed=20 if seed == 1 else 40,
            first_perfect=15 if ok else None,
            tokens=123 if ok else None,
            complete=ok,
            delivered=ok,
            mode_ok=True,
            passed=ok,
            versions=[],
        )
        for seed in (1, 2)
        for mode in PATHS
        for ok in (seed == 1 or mode != "single",)
    ]
    d = describe(rows)
    assert d["single"]["pairs"] == 1 and d["single"]["tokens"] is None
    assert d["single"]["success_time"] == 20 and d["single"]["score"] == 50
    assert d["team"]["success_time"] == 30 and d["team"]["pair_time"] == 20


def test_export_replays_artifacts_and_catches_inconsistent_receipts(tmp_path):
    from copy import deepcopy

    from benchmarks.harness.challenge_evidence import check_record, summarize

    output = (REFERENCES / "regression.jsonl").read_text()
    record = dict(
        case="regression",
        mode="single",
        start=300,
        elapsed=25,
        stop="idle",
        score=32,
        passed=True,
        mode_ok=True,
        ui_ok=True,
        transport_ok=True,
        format_ok=True,
        inputs_preserved=True,
        requests=1,
        approvals=0,
        usage=dict(prompt=120, completion=20, cached=30),
        first_file=18,
        attempts=[dict(time=318, file="solution.json", output=output)],
        output=output,
        parent="private-id",
        members={},
        sub_finished=[],
        sub_notices=0,
    )

    def tool(op, file, at):
        return dict(tool=op, file=file, sub=False, session=record["parent"], time=300 + at, ok=True)

    trace = {
        "events": [tool("read", "budget.md", 2), tool("write", "solution.json", 18)],
        "requests": [
            dict(start=301, end=317, status=200, model="hy4-flash-free", prompt=120, completion=20, cached=30)
        ],
    }
    write(tmp_path / "score.json", json.dumps(record))
    write(tmp_path / "trace.json", json.dumps(trace))
    row = summarize(tmp_path, 1)
    assert row["complete"] and row["tokens"] == 140
    assert row["portfolio"]["spent"] == 69 and row["portfolio"]["n"] == 11
    assert str(record["parent"]) not in json.dumps(row)
    check_record(row)
    for field, key, value in [
        ("versions", "actor", "其他"),
        ("calls", "status", 502),
        ("calls", "completion", 0),
        ("events", "at", 99),
    ]:
        invalid = deepcopy(row)
        invalid[field][-1][key] = value
        with pytest.raises(ValueError):
            check_record(invalid)
    row["portfolio"]["n"] = 1
    with pytest.raises(ValueError, match="测试集覆盖"):
        check_record(row)


def test_matrix_keeps_capped_file_and_stops_on_lost_service(monkeypatch, tmp_path):
    from benchmarks.harness import challenge_run
    from benchmarks.harness.challenge_suite import series

    calls = []

    def stub(seed, case, mode, destination, headers):
        calls.append((seed, case, mode))
        assert not destination.exists()
        return dict(
            seed=seed,
            case=case,
            mode=mode,
            score=32,
            passed=False,
            stop="request_limit" if len(calls) == 1 else "idle",
            transport_ok=False,
            mode_ok=False,
            ui_ok=False,
            elapsed=180,
            usage={"prompt": None, "completion": None},
            requests=65,
        )

    monkeypatch.setattr(challenge_run, "trial", stub)
    rows = challenge_run.matrix(tmp_path / "batch", dict, rounds=2, suite="regression")
    assert len(rows) == 2 and all(r["score"] == 32 and not r["passed"] for r in rows)
    assert calls == list(series(2, "regression"))[:2]
    assert json.loads((tmp_path / "batch/results.json").read_bytes()) == rows
    with pytest.raises(FileExistsError):
        challenge_run.matrix(tmp_path / "batch", dict)


def test_retain_last_green_uses_only_public_samples():
    from benchmarks.harness.challenge_evidence import retain_public

    row = {"versions": []}
    assert retain_public(row) is None
    versions: list[dict[str, int | None]] = [
        dict(public_ok=True, score=32),
        dict(public_ok=True, score=11),
        dict(public_ok=False, score=13),
    ]
    assert retain_public({"versions": versions}) is versions[1]
    assert retain_public({"versions": versions[:2]}) is versions[1]
    assert retain_public({"versions": versions[2:]}) is versions[2]
    versions.append(dict(public_ok=None, score=0))
    assert retain_public({"versions": versions}) is versions[-1]


def test_largest_planner_cases_have_independent_optimal_plans():
    from benchmarks.harness.challenge_boundary import boundary_cases, replay

    cases = boundary_cases()
    assert len(cases) == 8
    for case, expected in cases.values():
        assert solve_release(case) == expected
        assert len(case["actions"]) <= 48
    assert len(cases["深-12"][1][2]) == 4095
    assert len(cases["宽-12"][1][2]) == 12
    source = reference("release_reverse")
    assert all(value == ["通过"] for value in replay(source, 1).values())
    for seed in [1, 2]:
        assert all(make("release", seed).grade(source).values())


def test_multiple_deliverables_have_independent_sample_receipts(tmp_path, monkeypatch):
    from benchmarks.harness import mode_box
    from benchmarks.harness.challenge_project import Project
    from benchmarks.harness.challenge_suite import series
    import sys

    rows = list(series(suite="project"))
    assert len(rows) == 8 and not (set(rows) & set(series()))
    assert [r[2] for r in rows[:4]] == [r[2] for r in reversed(rows[4:])]
    monkeypatch.setitem(sys.modules, "tools.mode_box", mode_box)
    monkeypatch.setattr(mode_scope, "__file__", str(tmp_path / "plugins/system-hooks/hooks/mode_scope.py"))
    work = tmp_path / "data/workspaces/默认项目"
    work.mkdir(parents=True)
    (tmp_path / "attempts").mkdir()
    (tmp_path / "events").mkdir()
    task = Project(2)
    spec = dict(artifact=task.artifact, inputs=list(task.files), challenge=True, deliveries=task.deliveries)
    write(tmp_path / "case.json", json.dumps(spec))
    write(tmp_path / "public.json", json.dumps(task.public))
    assert len(task.files) == 15

    def permitted(op, name):
        return not mode_scope.hook("PreToolUse", dict(tool_name_native=op, tool_input={"path": name}))

    solutions = {file: reference(module.name) for file, module in task.parts.items()}
    for file, checks in task.deliveries.items():
        assert permitted("read", file) and permitted("write", file) and permitted("read", checks)
        assert not permitted("write", checks) and not permitted("write", "../" + file)
        write(work / file, solutions[file])
        mode_scope.hook("PostToolUse", dict(tool_name_native="write", tool_input={"path": file}, result_success=True))

    assert not permitted("write", task.artifact) and not permitted("read", "checks.json")
    for item in task.deliveries.values():
        hits = json.loads((work / item).read_bytes())
        assert hits and all("value" in obs and same(obs["value"], obs["expected"]) for obs in hits)
    assert sum(task.grade(json.dumps(solutions)).values()) == 96
    assert sum(task.grade(json.dumps({"mail.js": solutions["mail.js"]})).values()) == 32


def test_project_timeline_scores_coexisting_versions_only():
    from benchmarks.harness.challenge_project import timeline

    def v(t, n):
        return dict(time=t, actor="X", score=n, other_writer_no_read=False)

    parts = {"a": {"versions": [v(1, 32), v(3, 0)]}, "b": {"versions": [v(2, 32)]}, "c": {"versions": [v(4, 32)]}}
    history = timeline(parts)
    assert [event["score"] for event in history] == [32, 64, 32, 64]
    assert history[-1]["file"] == "c"


def test_budget_replay_counts_whole_overlapping_calls_and_preserves_regressions():
    from benchmarks.harness.challenge_evidence import at_budget, version_costs

    sample = {
        "calls": [
            {"at": 1, "end": 7, "prompt": 4, "completion": 8, "cached": 3},
            {"at": 0.1, "end": 2, "prompt": 5, "completion": 15, "cached": 0},
            {"at": 3, "end": 4, "prompt": 9, "completion": 1},
            {"at": 8, "end": 9, "prompt": None, "completion": 12},
        ],
        "versions": [{"time": 2.5, "score": 32}, {"time": 5, "score": 6}, {"time": 8.5, "score": 18}],
    }
    assert [r[1:] for r in version_costs(sample)] == [(2, 32, 0), (3, 42, 0), (4, 54, 1)]
    assert at_budget(sample, requests=1) == (0, 0)
    assert at_budget(sample, requests=2) == (32, 32)
    assert at_budget(sample, requests=4) == (18, 18)
    assert at_budget(sample, tokens=31) == (0, 0)
    assert at_budget(sample, tokens=32) == (32, 32)
    assert at_budget(sample, tokens=53) == (6, 6)
    assert at_budget(sample, tokens=100) == (6, 18)
    sample["versions"][-1]["score"] = 0
    assert at_budget(sample, tokens=100) == (0, 6)
    with pytest.raises(ValueError):
        at_budget(sample, requests=3, tokens=50)
    assert at_budget({"calls": [], "versions": []}, tokens=10) == (0, 0)
