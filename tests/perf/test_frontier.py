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


@pytest.mark.parametrize("case", ["settlement", "signals", "digest", "permissions", "shortlist", "hubs"])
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
        assert summary["final"]["deliveries"] == 2 * len(bench.TASKS) - summary["first"]["passed"]
        assert summary["all_attempts"]["requests"] >= summary["final"]["requests"]
        assert summary["final"]["requests"] >= summary["final"]["main"]
        assert summary["final"]["tokens"] == summary["final"]["known_tokens"]
    assert result["fox"]["all_attempts"]["unknown_requests"] > 0
    assert result["fox"]["all_attempts"]["tokens"] is None
    with pytest.raises(ValueError):
        bench.report([])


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
