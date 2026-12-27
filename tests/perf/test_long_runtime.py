"""只使用本地回执验证限额、补轮、工具轮次和累计资源统计。"""

import io
import json
from pathlib import Path

import pytest

from benchmarks.harness import long_runtime as bench
from benchmarks.harness.cross_bridge import Bridge
from benchmarks.harness.cross_meter import collect_messages
from benchmarks.harness.cross_runtime import summarize
from benchmarks.harness.long_report import compare, totals, verify_run
from tools.eol_guard import write_text_keep_eol as write


def receipt(**kw):
    return dict(
        dict(
            start=0.1,
            end=0.9,
            model=bench.MODEL,
            upstream_limit=bench.OUTPUT,
            tools=3,
            calls=[],
            http=200,
            finish="stop",
            input=100,
            output=5,
            total=105,
            cached=67,
            reasoning=1,
        ),
        **kw,
    )


def test_native_messages_stream_no_double_count():
    r = {"calls": [], "http": 200}
    collect_messages(
        r, dict(type="message_start", message=dict(model=bench.MODEL, usage={"input_tokens": 0, "output_tokens": 0}))
    )
    collect_messages(r, dict(type="content_block_start", content_block=dict(type="tool_use", name="Read")))
    collect_messages(
        r,
        dict(
            type="message_delta",
            delta={"stop_reason": "tool_use"},
            usage=dict(
                input_tokens=31,
                cache_read_input_tokens=67,
                cache_creation_input_tokens=2,
                output_tokens=5,
                opencode={"tokens": {"reasoning": 1}},
            ),
        ),
    )
    assert summarize([r]) == summarize([receipt()])
    assert r["finish"] == "tool_calls" and r["calls"] == ["Read"]
    collect_messages(r, dict(delta={"stop_reason": "max_tokens"}))
    assert r["finish"] == "length"


def test_codex_truncation_is_incomplete():
    bridge = Bridge(io.BytesIO())
    bridge.finish(receipt(finish="length"))
    event = json.loads(next(s[6:] for s in bridge.writer.getvalue().splitlines() if s.startswith(b"data: ")))
    assert event["type"] == "response.incomplete"
    assert event["response"]["incomplete_details"]["reason"] == "max_output_tokens"


def test_network_retry_continue_and_stop_at_first_full_pass(tmp_path, monkeypatch):
    example = (Path(__file__).parents[1] / "plugins/fixtures/modes/regression.jsonl").read_text()
    task, question, _, _ = bench.prepare("regression", 17)
    prompts = []

    def fake(root, work, name, prompt):
        prompts.append(prompt)
        artifact = work / task.artifact
        records = [receipt(tools=0), receipt()]
        if len(prompts) == 1:
            records[-1] = dict(
                start=0.1,
                end=0.9,
                http=200,
                tools=1,
                calls=[],
                error="RemoteProtocolError",
                upstream_limit=bench.OUTPUT,
            )
        elif len(prompts) == 2:
            write(artifact, task.files["example.json"])
        else:
            assert artifact.read_text() == task.files["example.json"]
            write(artifact, example)
        return dict(done=len(prompts) > 1, records=records, elapsed_s=1, status="exit", **summarize(records))

    monkeypatch.setattr(bench, "deliver", fake)
    data = bench.run("regression", "dsh", tmp_path)
    assert prompts == [question, question, question + bench.CONTINUE]
    verify_run(data)
    s = totals([data])
    assert s["turns"] == 2 and s["retries"] == 1 and s["seconds"] == 3
    assert s["first_score"] < 10 and s["score"] == 32
    assert s["main_calls"] == 3 and s["requests"] == 6
    assert s["tokens"] is None and s["known_tokens"] == 525 and s["missing_receipts"] == 1
    for changes in (dict(turn=3), dict(score=31), dict(prompt_hash="bad"), dict(tokens=5)):
        with pytest.raises(ValueError):
            verify_run({**data, "rounds": [*data["rounds"][:-1], {**data["rounds"][-1], **changes}]})


def test_incomplete_retains_all_rounds_and_counts_last(tmp_path, monkeypatch):
    def fake(*args):
        records = [receipt(finish="length")]
        return dict(done=True, records=records, elapsed_s=1, status="exit", **summarize(records))

    monkeypatch.setattr(bench, "deliver", fake)
    data = bench.run("regression", "fox", tmp_path)
    verify_run(data)
    assert len(data["rounds"]) == bench.MAX_TURNS and not data["rounds"][-1]["complete"]
    with pytest.raises(ValueError):
        verify_run({**data, "rounds": data["rounds"][:-1]})
    with pytest.raises(FileExistsError):
        bench.run("regression", "fox", tmp_path)


def test_compare_pairs_six_agents():
    runs = []
    for case in bench.ORDERS:
        for name in bench.AGENTS:
            ok = case != "regression" or name != "pi"
            r = dict(records=[receipt()], score=32 if ok else 28, passed=ok, turn=1, elapsed_s=10, network_retry=False)
            runs.append(dict(client=name, case=case, seed=17, rounds=[r]))
    stats = compare(runs)
    assert len(stats["common"]) == 4
    assert stats["all"]["pi"]["score"] == 156 and stats["paired"]["pi"]["score"] == 128
    assert stats["paired"]["fox"]["main_calls"] == 4
    with pytest.raises(ValueError):
        compare(runs[:-1])
