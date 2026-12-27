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
        ("compare", ["read"] * 3, 1),
        ("search", ["grep"], 1),
        ("symbols", ["read"], 1),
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


def test_request_count_is_separate_from_billed_tokens(tmp_path):
    from benchmarks.harness.efficiency import Trial

    class Encoder:
        name = "test"
        encode_ordinary = staticmethod(str.encode)

    trial = Trial(tmp_path, "answer", "test", None, tokenizer=Encoder())
    fn = {"name": "lookup", "description": "查询", "parameters": {"type": "object"}}
    body = {"messages": [{"role": "user", "content": "test"}], "tools": [{"type": "function", "function": fn}]}
    trial.reply(body)
    row = trial.rounds[0]
    assert row["encoding"] == "test" and row["request_json_tokens"] > row["tools_json_tokens"] > 0
    assert row["input"] is row["output"] is None


def test_opencode_uses_synthetic_tools_and_stops_at_request_cap(tmp_path):
    import httpx

    from benchmarks.harness.efficiency import Trial

    calls = []

    def respond(request):
        calls.append(request)
        call = dict(type="function", id="r1", function=dict(name="read", arguments='{"path":"config.ini"}'))
        return httpx.Response(
            200,
            json=dict(
                model="upstream",
                choices=[dict(finish_reason="tool_calls", message=dict(tool_calls=[call]))],
                usage=dict(prompt_tokens=23, completion_tokens=7),
            ),
        )

    with httpx.Client(base_url="https://test.invalid/", transport=httpx.MockTransport(respond)) as client:
        trial = Trial(tmp_path, "read", "test-free", client, opencode=True, max_requests=1)
        body = {"messages": [{"role": "user", "content": "read config.ini"}], "tools": []}
        reply = trial.reply(body)
        with pytest.raises(AssertionError, match="请求上限"):
            trial.reply(body)
    assert len(calls) == trial.requests == 1
    assert calls[0].url.path == "/chat/completions"
    assert json.loads(calls[0].content)["model"] == "test-free"
    assert reply["tool_calls"][0]["function"]["name"] == "read"
    assert trial.rounds[0]["input"] == 23 and trial.rounds[0]["returned_model"] == "upstream"


@pytest.mark.parametrize("model,key", [("paid", ""), ("test-free", "enc:locked")])
def test_opencode_rejects_nonfree_or_locked_credentials(model, key):
    from benchmarks.harness.efficiency import _opencode_client

    with pytest.raises(AssertionError):
        _opencode_client(model, key)
