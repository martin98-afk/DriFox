"""只模拟官方 CLI 的事件流，禁止测试触发在线调用。"""

import json
import subprocess
from pathlib import Path

import pytest

from benchmarks.harness import opencode_cli as oc
from benchmarks.harness.efficiency import Trial


@pytest.fixture
def cli(monkeypatch, tmp_path):
    monkeypatch.setattr(oc.shutil, "which", lambda _: str(tmp_path / "opencode"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "excluded")
    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
    client = oc.FreeCLI("sample-free")
    try:
        yield client
    finally:
        client.close()


def test_refuse_paid_model_and_locked_credentials(monkeypatch):
    with pytest.raises(AssertionError, match="免费模型"):
        oc.FreeCLI("sample")
    monkeypatch.setenv("OPENCODE_API_KEY", " enc:v2:locked")
    with pytest.raises(AssertionError, match="已解锁"):
        oc.FreeCLI("sample-free")


def fake_cli(monkeypatch, text, *, cost=0, extra=()):
    def run(cmd, *, cwd, env, input, **kwargs):
        assert cmd[1:5] == ["run", "--pure", "--model", "opencode/sample-free"]
        assert Path(cwd).is_dir() and not list(Path(cwd).iterdir())
        assert "ANTHROPIC_API_KEY" not in env and "OPENCODE_API_KEY" not in env
        config = json.loads(env["OPENCODE_CONFIG_CONTENT"])
        assert config["permission"] == {"*": "deny"} and config["share"] == "disabled"
        assert config["agent"]["reviewer"]["steps"] == 1
        assert "synthetic" in input and kwargs["timeout"] > 0
        tokens = dict(input=11, output=7, reasoning=3, cache=dict(read=5, write=2))
        events = [
            *extra,
            dict(type="text", part=dict(text=text)),
            dict(type="step_finish", part=dict(cost=cost, tokens=tokens)),
        ]
        return subprocess.CompletedProcess(cmd, 0, "\n".join(map(json.dumps, events)), "")

    monkeypatch.setattr(oc.subprocess, "run", run)


def test_cli_isolated_single_step_and_usage(cli, monkeypatch):
    call = dict(name="read", arguments=dict(path="config.ini"))
    fake_cli(monkeypatch, json.dumps(dict(calls=[call, call])))
    blocks, usage = cli.decide({}, 3)
    assert [b["id"] for b in blocks] == ["oc3_0", "oc3_1"]
    assert blocks[0]["input"] == call["arguments"]
    assert usage == {"prompt_tokens": 18, "completion_tokens": 10, "prompt_tokens_details": {"cached_tokens": 5}}
    assert oc.decision('{"answer":"42"}', 4) == [{"type": "text", "text": "42"}]


@pytest.mark.parametrize("text", ["none", "[]", '{"answer":"42","calls":[]}', '{"calls":[]}', '{"calls":[{}]}'])
def test_invalid_cli_decision(text):
    with pytest.raises((AssertionError, ValueError)):
        oc.decision(text, 1)


def test_cli_denies_local_tools_and_nonfree_steps(cli, monkeypatch):
    fake_cli(monkeypatch, "{}", cost=1)
    with pytest.raises(AssertionError, match="免费单步"):
        cli.decide({}, 1)
    fake_cli(monkeypatch, "{}", extra=[{"type": "tool_use"}])
    with pytest.raises(AssertionError, match="本地工具"):
        cli.decide({}, 1)


def test_cli_uses_same_allowlist_and_request_limit(cli, monkeypatch, tmp_path):
    fake_cli(monkeypatch, '{"calls":[{"name":"bash","arguments":{}}]}')
    trial = Trial(tmp_path, "read", cli.model, cli, max_requests=1)
    body = {"messages": [{"role": "user", "content": "read config.ini"}], "tools": []}
    with pytest.raises(AssertionError, match="白名单"):
        trial.reply(body)
    with pytest.raises(AssertionError, match="请求上限"):
        trial.reply(body)


@pytest.mark.parametrize("timeout", [True, False])
def test_cli_quota_error_does_not_expose_provider_details(cli, monkeypatch, timeout):
    def run(cmd, **kwargs):
        error = "Free usage limit reached: private details"
        if timeout:
            logs = Path(kwargs["env"]["XDG_DATA_HOME"]) / "opencode/log"
            logs.mkdir(parents=True)
            (logs / "test.log").write_bytes(error.encode())
            raise subprocess.TimeoutExpired(cmd, 55)
        return subprocess.CompletedProcess(cmd, 1, "", error)

    monkeypatch.setattr(oc.subprocess, "run", run)
    with pytest.raises(RuntimeError, match="^OpenCode 免费用量已达上限$"):
        cli.decide({}, 1)
