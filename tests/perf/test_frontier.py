"""综合题的协议、判分反例与真实归档离线校验。"""

import copy
import io
import json
from pathlib import Path

import pytest

from benchmarks.harness import frontier as bench
from benchmarks.harness.cross_report import read_rows
from benchmarks.harness.general_scenarios import parse, table
from benchmarks.harness.messages_bridge import MessagesBridge
from tools.eol_guard import write_text_keep_eol as write

ARCHIVE = Path(bench.__file__).with_name("frontier-six-20261228.jsonl")


@pytest.fixture(scope="module")
def records():
    return read_rows(ARCHIVE)


def sample(records, case):
    return next(d for d in records if d["case"] == case and d["rounds"][-1]["passed"])


def test_native_messages_replay_has_no_reasoning_or_token_estimates():
    output = io.BytesIO()
    bridge = MessagesBridge(output)
    req = bridge.translate(
        dict(
            stream=True,
            system=[{"type": "text", "text": "rules"}],
            messages=[
                {"role": "user", "content": "read now"},
                {
                    "role": "assistant",
                    "content": [{"type": "tool_use", "id": "first", "name": "read", "input": {"x": 2}}],
                },
                {
                    "role": "user",
                    "content": [
                        {"type": "tool_result", "tool_use_id": "first", "content": [{"type": "text", "text": "text1"}]},
                        {"type": "text", "text": "updated"},
                    ],
                },
            ],
            tools=[dict(name="read", description="doc", input_schema={"type": "object"})],
        )
    )
    assert [r["role"] for r in req["messages"]] == ["system", "user", "assistant", "tool", "user"]
    assert req["messages"][3] == dict(role="tool", tool_call_id="first", content="text1")
    assert req["tools"][0]["function"]["parameters"] == {"type": "object"}
    for index, name, value in [(0, "read", '{"x":'), (1, "list", "{}"), (0, "", "5}")]:
        call: dict = dict(index=index, function=dict(name=name, arguments=value))
        if name:
            call.update(id=f"tool-{index}")
        bridge.feed(dict(choices=[dict(delta=dict(reasoning_content="never-forward", tool_calls=[call]))]))
    bridge.finish(dict(model=bench.MODEL, finish="tool_calls", input=105, output=15))
    events = [json.loads(line[6:]) for line in output.getvalue().splitlines() if line.startswith(b"data: ")]
    assert events[0]["type"] == "message_start" and events[-1]["type"] == "message_stop"
    assert [e["delta"]["partial_json"] for e in events if e["type"] == "content_block_delta"] == ['{"x":5}', "{}"]
    assert events[-2]["usage"] == dict(input_tokens=105, output_tokens=15)
    assert b"never-forward" not in output.getvalue()


@pytest.mark.parametrize("case", bench.TASKS)
def test_seeded_blind_grading(case):
    task = bench.build(case, 73)
    again = bench.build(case, 73)
    variant = bench.build(case, 89)
    assert bench.identity(task) == bench.identity(again) != bench.identity(variant)
    assert task.output not in task.inputs
    blank = task.grade("")
    for invalid in ("已完成", ",,,\n,\nA", '"', "a,b,c\n-,-,-\n"):
        checks = task.grade(invalid)
        assert not all(checks.values()) and checks.keys() == blank.keys()


def test_artifact_must_be_real_and_inputs_preserved(records, tmp_path):
    data = sample(records, "salon")
    task = bench.build("salon", data["seed"])
    r = data["rounds"][-1]
    for k, v in task.inputs.items():
        write(tmp_path / k, v)

    def score():
        return bench.grade(task, dict(r, **bench.capture(tmp_path, task)))

    out = tmp_path / task.output
    assert not score()["passed"]
    write(out, r["source"])
    assert score()["passed"]
    source = tmp_path / next(iter(task.inputs))
    write(source, "different")
    assert not score()["passed"] and not score()["intact"]
    out.unlink()
    out.symlink_to(source)
    assert not score()["exists"]


def test_salon_accepts_another_valid_layout_but_detects_a_missing_guest(records):
    task = bench.build("salon", bench.SEED)
    rows = parse(sample(records, "salon")["rounds"][-1]["source"])
    for row in rows[1:]:
        row[3:] = reversed(row[3:])
    assert all(task.grade(table([rows[0], *reversed(rows[1:])])).values())
    rows[1][-1] = rows[1][-2]
    assert not all(task.grade(table(rows)).values())


def test_folio_guards_invisible_spacing_and_archived_content(records):
    task = bench.build("folio", bench.SEED)
    text = sample(records, "folio")["rounds"][-1]["source"]
    assert all(task.grade(text).values())
    for bad in (text.replace("  \n", "\n", 1), text.replace("上期快照", "上周快照", 1), text + "\n"):
        assert not task.grade(bad)["整稿"]


@pytest.mark.parametrize(
    "case",
    ["settlement", "signals", "digest", "permissions", "shortlist", "hubs", "board", "waitlist", "witness", "stock"],
)
def test_one_missing_value_cannot_pass_even_in_correctly_shaped_csv(records, case):
    task = bench.build(case, bench.SEED)
    row = next(d for d in records if d["case"] == case and d["rounds"][-1]["source"])["rounds"][-1]
    rows = parse(row["source"])
    assert len(rows) > 1
    rows[1][-1] = "invalid"
    assert not all(task.grade(table(rows)).values())


def test_all_clients_ran_identical_tasks_and_retries_are_visible(records):
    result = bench.report(records)
    assert len(records) == len(bench.AGENTS) * len(bench.TASKS)
    for client in bench.AGENTS:
        summary = result[client]
        assert summary["first"]["deliveries"] == len(bench.TASKS)
        batches = summary["groups"]
        assert batches["supplement"]["first"]["tasks"] == len(bench.SUPPLEMENT)
        for stage in ("first", "final"):
            for field in ("passed", "tasks", "requests", "main", "deliveries", "known_tokens"):
                assert sum(batch[stage][field] for batch in batches.values()) == summary[stage][field]
            assert 0 < summary[stage]["request_s"] <= summary[stage]["elapsed_s"]
        for key, subset in [("common_first", "paired_first"), ("common", "paired")]:
            assert summary[key]["tasks"] == summary[key]["passed"] == len(result[subset])
        assert summary["common_first"]["deliveries"] == len(result["paired_first"])
        assert summary["final"]["deliveries"] == 2 * len(bench.TASKS) - summary["first"]["passed"]
        assert summary["all_attempts"]["requests"] >= summary["final"]["requests"]
        assert summary["final"]["requests"] >= summary["final"]["main"]
        assert summary["final"]["tokens"] == summary["final"]["known_tokens"]
    assert result["fox"]["all_attempts"]["unknown_requests"] > 0
    assert result["fox"]["all_attempts"]["tokens"] is None
    original = result["fox"]["original_first"]
    assert original["requests"] > 0 and original["unknown_requests"] > 0
    assert result["fox"]["all_attempts"]["known_tokens"] > result["fox"]["final"]["tokens"]
    with pytest.raises(ValueError):
        bench.report([])


def test_request_intervals_exclude_gaps_and_do_not_double_count_concurrent_calls():
    row: dict = dict(
        elapsed_s=12.0,
        records=[dict(start=5, end=9), dict(start=2, end=6), dict(start=11, end=13), dict(start=3, end=4)],
    )
    assert bench.request_seconds(row) == 8.0
    row["records"].append(dict(start=11))
    assert bench.request_seconds(row) is None


def test_budget_uses_all_requests_including_earlier_deliveries():
    # 补交请求不会从零开始计，辅助请求与失败题也不得虚增预算内完成数。
    def attempt(n, passed):
        return dict(records=[{}] * n, passed=passed, earned=int(passed), possible=1, elapsed_s=1, metered=False, main=1)

    data = [
        dict(rounds=[attempt(4, False), attempt(7, True)]),
        dict(rounds=[attempt(5, True)], interrupted=[attempt(2, False)]),
        dict(rounds=[attempt(1, False), attempt(2, False)]),
    ]
    first = bench.aggregate(data, first=True)
    assert first["passed_within"]["5"] == 1 and first["passed_within"]["80"] == 1
    final = bench.aggregate(data)
    assert final["passed_within"]["10"] == 1 and final["passed_within"]["15"] == 2
    raw = bench.aggregate(data, include_interrupted=True)
    assert raw["passed_within"]["5"] == 0 and raw["passed_within"]["10"] == 1
    assert raw["requests"] == 21 and raw["unknown_requests"] == 21 and raw["tokens"] is None


def test_cannot_swap_files_prompts_usage_or_replace_an_answered_sample(records):
    orig = sample(records, "salon")
    for field in ("prompt_hash", "tokens", "source", "main", "checks", "earned"):
        d = copy.deepcopy(orig)
        r = d["rounds"][-1]
        r[field] = "corrupt" if field in ("prompt_hash", "source") else -1
        with pytest.raises(ValueError):
            bench.verify(d)
    d = copy.deepcopy(orig)
    d["rounds"][0]["records"][0]["upstream_model"] = "other"
    with pytest.raises(ValueError):
        bench.verify(d)
    with pytest.raises(ValueError):
        bench.verify(dict(orig, interrupted=[orig["rounds"][-1]]))


def test_source_labels_and_bare_work_numbers_are_equivalent_but_evidence_is_exact(records):
    task = bench.build("permissions", bench.SEED)
    rows = parse(sample(records, "permissions")["rounds"][-1]["source"])
    for row in rows[1:]:
        row[0] = row[0].removeprefix("作品")
    assert all(task.grade(table(rows)).values())
    for row in rows[1:]:
        row[0] = "作品" + row[0]
    assert all(task.grade(table(rows)).values())
    rows[1][3] = "作品" + rows[1][3]
    assert sum(not v for v in task.grade(table(rows)).values()) == 1
    rows[1][0] = "作品" + rows[1][0]
    assert not task.grade(table(rows))["清单"]


def test_clock_sign_is_measured_independently_of_range_and_query(records):
    task = bench.build("signals", bench.SEED)
    text = sample(records, "signals")["rounds"][-1]["source"]
    rows = parse(text)
    row = next(row for row in rows[1:] if row[5] != row[7])
    row[5], row[7] = row[7], row[5]
    checks = task.grade(table(rows))
    assert [k for k, v in checks.items() if not v] == [row[0] + "计数"]


def test_incomplete_delivery_keeps_file_evidence_and_cannot_be_replaced(records):
    complete = sample(records, "salon")["rounds"][-1]
    result = bench.grade(bench.build("salon", bench.SEED), dict(complete, done=False))
    assert all(result["checks"].values()) and result["exists"]
    assert not result["passed"] and result["earned"] == 0
    assert not bench.interrupted(dict(complete, done=False, metered=False))
    first = next(d for d in records if d.get("interrupted"))["interrupted"][0]
    assert bench.interrupted(first)


def test_same_seed_recovery_keeps_raw_attempt_and_does_not_send_grades(records, tmp_path, monkeypatch):
    example = next(d for d in records if d.get("interrupted"))
    case, client, seed = example["case"], example["client"], example["seed"]
    path = tmp_path / f"{case}-{client}-{seed}.json"
    bench.checkpoint(path, dict(example, rounds=example["interrupted"][:1], interrupted=[]))
    task = bench.build(case, seed)

    def replay(root, work, name, prompt):
        assert prompt == bench.PREFIX + task.prompt
        assert set(p.name for p in work.iterdir()) == set(task.inputs)
        row = copy.deepcopy(example["rounds"][0])
        write(work / task.output, row["source"])
        return row

    monkeypatch.setattr(bench, "deliver", replay)
    bench.run(case, client, seed, tmp_path, recover=True)
    data = json.loads(path.read_bytes())
    assert data["interrupted"] == example["interrupted"][:1] and data["rounds"] == example["rounds"][:1]


def test_review_only_has_original_inputs_and_last_submission(records, tmp_path, monkeypatch):
    example = next(d for d in records if len(d["rounds"]) == 2 and d["rounds"][0]["source"])
    case, client, seed = example["case"], example["client"], example["seed"]
    path = tmp_path / f"{case}-{client}-{seed}.json"
    bench.checkpoint(path, dict(example, rounds=example["rounds"][:1]))
    task = bench.build(case, seed)
    seen = []

    def replay(root, work, name, prompt):
        seen.append(prompt)
        assert sorted(p.name for p in work.iterdir()) == sorted([*task.inputs, task.output])
        assert (work / task.output).read_bytes().decode() == example["rounds"][0]["source"]
        row = copy.deepcopy(example["rounds"][1])
        (work / task.output).unlink()
        if row["source"]:
            write(work / task.output, row["source"])
        return row

    monkeypatch.setattr(bench, "deliver", replay)
    bench.run(case, client, seed, tmp_path, review=True)
    assert seen == [bench.PREFIX + task.prompt + bench.REVIEW]
    assert json.loads(path.read_bytes()) == example
