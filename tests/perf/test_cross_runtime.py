"""只使用本地合成回执和题库。不得触发真实客户端或模型调用。"""

import io
import json

import pytest

from benchmarks.harness.cross_bridge import Bridge
from benchmarks.harness.cross_meter import collect
from benchmarks.harness.cross_report import CLIENTS, history, known_usage, matrix, summary, verify
from benchmarks.harness.cross_runtime import MODEL, ORDERS, URL, prepare, score, summarize


def receipt():
    r = {"calls": [], "http": 200, "start": 0.1, "end": 0.9}
    collect(
        r,
        {
            "model": MODEL,
            "choices": [{"finish_reason": "stop"}],
            "usage": {
                "prompt_tokens": 15,
                "completion_tokens": 12,
                "total_tokens": 27,
                "prompt_tokens_details": {"cached_tokens": 8},
                "completion_tokens_details": {"reasoning_tokens": 5},
            },
        },
    )
    return r


def test_usage_includes_cache_and_reasoning_once():
    r = receipt()
    usage = summarize([r, r])
    assert usage == dict(metered=True, requests=2, tokens=54, input=30, output=24, cached=16, reasoning=10)
    for partial in [
        {},
        {**r, "model": "other"},
        {**r, "output": None},
        {**r, "total": 35},
        {**r, "error": "disconnect"},
    ]:
        bad = summarize([r, partial])
        assert bad["tokens"] is None and not bad["metered"]


def test_client_bridge_keeps_instructions_results_and_parallel_call_links():
    bridge = Bridge(io.BytesIO())
    tool = {"type": "function", "name": "read", "description": "Read a file", "parameters": {"type": "object"}}
    body = {
        "stream": True,
        "tools": [tool, {"type": "namespace", "name": "project", "tools": [tool]}],
        "instructions": "policy",
        "input": [
            {"role": "developer", "content": [{"type": "input_text", "text": "dev"}]},
            {"role": "user", "content": "task"},
            {"type": "function_call", "call_id": "A", "name": "read", "arguments": "{}"},
            {"type": "function_call", "call_id": "B", "namespace": "project", "name": "read", "arguments": "{}"},
            {"type": "function_call_output", "call_id": "B", "output": "result2"},
            {"type": "function_call_output", "call_id": "A", "output": "result1"},
        ],
    }
    payload = bridge.translate(body)
    assert payload["model"] == MODEL
    messages = payload["messages"]
    assert [r["content"] for r in messages] == ["policy", "dev", "task", "", "result2", "result1"]
    assert [r["role"] for r in messages] == ["system", "system", "user", "assistant", "tool", "tool"]
    assert [r["id"] for r in messages[3]["tool_calls"]] == ["A", "B"]
    assert [r["tool_call_id"] for r in messages[4:]] == ["B", "A"]
    assert messages[3]["tool_calls"][1]["function"]["name"] == "project__read"
    for idx, name in [(0, "read"), (1, "project__read")]:
        bridge.feed(
            {
                "choices": [
                    {"delta": {"tool_calls": [dict(index=idx, id=str(idx), function=dict(name=name, arguments="{"))]}}
                ]
            }
        )
    for idx in [1, 0]:
        bridge.feed({"choices": [{"delta": {"tool_calls": [dict(index=idx, function=dict(arguments="}"))]}}]})
    bridge.finish({**receipt(), "finish": "tool_calls"})
    events = [json.loads(line[6:]) for line in bridge.writer.getvalue().splitlines() if line.startswith(b"data: ")]
    resp = events[-1]["response"]
    assert [(i["call_id"], i["arguments"]) for i in resp["output"]] == [("0", "{}"), ("1", "{}")]
    assert resp["output"][1]["namespace"] == "project"
    assert resp["usage"]["total_tokens"] == 27
    with pytest.raises(ValueError):
        bridge.translate({**body, "previous_response_id": "not-in-input"})


@pytest.mark.parametrize("case", ORDERS)
def test_fixture_not_leaking_grader(case):
    task, prompt, files, digest = prepare(case, 17)
    assert task.artifact not in files and task.artifact in prompt
    assert "checks.json" not in str(files)
    assert digest == prepare(case, 17)[-1]
    result = score(task, "")
    assert result["score"] == 0 and len(result["failed"]) == 32 and not result["valid"]


def test_replay_validates_digest_source_and_receipts():
    task, _, _, digest = prepare("regression", 17)
    row = dict(
        client="codex",
        case="regression",
        seed=17,
        model=MODEL,
        endpoint=URL,
        digest=digest,
        elapsed_s=1.1,
        passed=False,
        done=True,
        intact=True,
        records=[receipt()],
        source="",
        cli_usage={"input_tokens": 15, "output_tokens": 12},
        **summarize([receipt()]),
        **score(task, ""),
    )
    assert verify(row) is None
    partial = {"start": 1.0, "http": 200, "model": MODEL}
    records = [receipt(), partial]
    interrupted = {**row, "done": False, "records": records, **summarize(records)}
    assert verify(interrupted) is None
    assert known_usage([row, interrupted]) == {"known_tokens": 54, "missing_receipts": 1}
    with pytest.raises(ValueError):
        verify({**interrupted, "done": True})
    for changes in (
        dict(tokens=999),
        dict(records=[{**receipt(), "upstream_limit": 8192}]),
        dict(records=[{**receipt(), "model": "unexpected"}]),
        dict(score=32),
        dict(passed=True),
        dict(digest="wrong"),
        dict(endpoint="wrong"),
        dict(cli_usage={"input_tokens": 0, "output_tokens": 12}),
    ):
        with pytest.raises(ValueError):
            verify({**row, **changes})


def test_pairing_includes_only_full_joint_success_and_preserves_unknown_usage():
    rows: list[dict] = [
        dict(
            case=k,
            client=n,
            started="2026-12-27T23:55:00+08:00",
            seed=17,
            digest=k,
            passed=True,
            records=[receipt(), receipt()],
            requests=2,
            score=32,
            elapsed_s=3,
            input=40,
            output=5,
            tokens=45,
            reasoning=None,
            cached=10,
        )
        for k in ORDERS
        for n in CLIENTS
    ]
    rows[0].update(passed=False, score=31, tokens=None, elapsed_s=0.5)
    result = summary(rows)
    assert result["attempts"]["fox"]["tokens"] is None
    assert result["attempts"]["fox"]["score"] == 159
    assert result["all_passed"]["fox"]["tokens"] == 180
    assert result["all_passed"]["hana"]["seconds"] == 12
    assert len(result["common"]) == 4
    lost = {
        **rows[1],
        "excluded_reason": "transport",
        "started": "2026-12-27T23:52:00+08:00",
        "records": [receipt(), dict(error="RemoteProtocolError")],
        "metered": False,
        "status": "error",
        "tokens": None,
        "score": 0,
        "passed": False,
    }
    retry = history(rows, [lost])
    assert retry["first"]["hana"]["score"] == 128
    assert retry["including_retries"]["hana"]["runs"] == 6
    assert retry["including_retries"]["hana"]["known_tokens"] == 27 * 11
    assert retry["including_retries"]["hana"]["missing_receipts"] == 1
    for invalid in ([lost, lost], [{**lost, "status": "timeout"}], [{**lost, "records": [receipt()]}]):
        with pytest.raises(ValueError):
            history(rows, invalid)
    for bad in (rows[:-1], rows + [rows[0]], [{**rows[0], "digest": "other"}, *rows[1:]]):
        with pytest.raises(ValueError):
            matrix(bad)
