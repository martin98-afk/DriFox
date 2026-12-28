"""通用任务的离线核对，评分器不能看到模型推理。"""

import copy
import json

import httpx
import pytest

from benchmarks.harness import fox_assistant as assistant
from benchmarks.harness.cross_report import read_rows


def delivered(case):
    return next(r for r in read_rows(assistant.INTERACTIONS)[1:] if r["arm"] == "fchat" and r["case"] == case)


@pytest.mark.parametrize("case", assistant.EDIT)
def test_edit_must_match_complete_file_and_use_only_allowed_tools(case):
    r = delivered(case)
    r["files"] = {"note.txt": r["delivered"]}
    assert assistant.correct(case, r)
    assert not assistant.correct(case, dict(r, files={"note.txt": r["delivered"] + " "}))
    assert not assistant.correct(case, dict(r, tools=[("read", True), ("bash", True)]))
    assert not assistant.correct(case, dict(r, done=False))


@pytest.mark.parametrize("case", assistant.CHAT)
def test_open_response_missing_or_wrong_format(case):
    r = dict(delivered(case), files={})
    assert assistant.correct(case, r)
    assert not assistant.correct(case, dict(r, answer=None))
    assert not assistant.correct(case, dict(r, answer=r["answer"] + "\n以下是解释"))


@pytest.mark.parametrize("case", assistant.OTHER)
def test_new_scenarios_do_not_allow_partial_answers_or_modified_inputs(case):
    prompt, original, expected = assistant.task(case)
    assert expected not in prompt
    r = dict(done=True, answer=expected, files=copy.deepcopy(original))
    assert assistant.correct(case, r)
    assert not assistant.correct(case, dict(r, answer=expected[:-1]))
    if original:
        r["files"][next(iter(original))] = "changed"
        assert not assistant.correct(case, r)


def test_command_model_and_credentials_are_route_specific(monkeypatch):
    from benchmarks.harness.cross_meter import COMMAND_MODEL, COMMAND_URL, meter
    from benchmarks.harness.cross_runtime import MODEL, summarize

    monkeypatch.setenv("COMMAND_CODE_API_KEY", "for-command")
    monkeypatch.setenv("OPENCODE_API_KEY", "only-for-go")
    seen = []

    def serve(request):
        seen.append((str(request.url), request.headers["Authorization"], json.loads(request.content)["model"]))
        return httpx.Response(
            200,
            json=dict(
                model=COMMAND_MODEL,
                choices=[{"message": {"content": "yes"}, "finish_reason": "stop"}],
                usage=dict(prompt_tokens=5, completion_tokens=2, total_tokens=7),
            ),
        )

    rows = []
    with httpx.Client(transport=httpx.MockTransport(serve)) as upstream:
        with meter(rows, command_code=True, client=upstream) as (url, gate):
            resp = httpx.post(
                url + "/chat/completions",
                headers={"Authorization": "Bearer " + gate},
                json={"model": MODEL, "messages": [{"role": "user", "content": "hello"}]},
                trust_env=False,
            )
            assert resp.status_code == 200
    assert seen == [(COMMAND_URL, "Bearer for-command", COMMAND_MODEL)]
    assert rows[0]["upstream_model"] == COMMAND_MODEL
    assert summarize(rows)["tokens"] == 7


def test_reject_different_upstream_and_mixed_samples():
    from benchmarks.harness.cross_meter import COMMAND_MODEL, collect_command
    from benchmarks.harness.fox_guidance_report import compare, verify

    rec = {}
    collect_command(rec, {"model": "unrelated"})
    collect_command(rec, {"model": COMMAND_MODEL})
    assert rec["error"] == "UnexpectedModel"
    r = dict(delivered("analysis"), files={}, sample=1, arm="base", provider="command")
    with pytest.raises(ValueError, match="上游模型"):
        verify(r)
    with pytest.raises(ValueError, match="重复测量"):
        compare([r, r])


def test_pair_includes_format_failure_but_excludes_missing_receipts():
    from benchmarks.harness.fox_guidance_report import pair

    good = dict(delivered("notice"), files={}, passed=True)
    miss = dict(good, answer=good["answer"] + "\n多一行", passed=False)
    data = {
        ("base", "notice", 1): good,
        ("goal", "notice", 1): miss,
        ("base", "notice", 2): good,
        ("goal", "notice", 2): dict(good, metered=False),
    }
    result = pair(data, ("base", "goal"), ["notice"])
    assert result["common"] == ["notice/1"]
    assert result["results"]["goal"]["passed"] == 0
    assert result["results"]["goal"]["tokens"] == good["tokens"]


def test_parallel_measurement_keeps_each_turn_separate():
    from benchmarks.harness.fox_guidance_report import batches

    one = {"records": [{"calls": ["a", "b"]}, {"calls": ["c", "d"]}]}
    row = {"rounds": [one, one], "request_shapes": [[0, 0, 0], [1, 2, 500], [0, 0, 0], [2, 2, 0]]}
    assert batches(row) == [dict(turn=1, request=1, calls=2, assistants=1, reasoning_chars=500)]
    assert not batches(one)
    row["request_shapes"].pop()
    with pytest.raises(ValueError):
        batches(row)
