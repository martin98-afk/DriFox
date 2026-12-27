"""用本地 SSE 驱动真实 CLI，逐轮核对回传证据、参数和落盘结果。"""

import json
import re
import subprocess
import sys

import pytest

from benchmarks.harness.local_model import endpoint
from benchmarks.harness.reliability import ROOT, environment
from tools.eol_guard import write_text_keep_eol


def _batch(*calls):
    return {
        "tool_calls": [
            dict(index=i, id=key, type="function", function=dict(name=name, arguments=args))
            for i, (key, name, args) in enumerate(calls)
        ]
    }


class _Recovery:
    failure = ""

    def __init__(self):
        self.trace = []

    def reply(self, body):
        self.trace.append(body["messages"])
        if len(self.trace) == 1:
            return _batch(
                ("east", "read", '{"path":"east.txt"}'),
                ("empty", "read", "{}"),
                ("broken", "write", '{"path":"west.txt","description":"update","content":"partial'),
                ("north", "read", '{"path":"north.txt"}'),
            )
        if len(self.trace) == 2:
            return _batch(("fixed", "read", '{"path":"west.txt",}'))
        # 第三轮若没有看到补读结果，模拟模型再发一次严格 JSON 请求。
        rows = {m["tool_call_id"]: m["content"] for m in body["messages"] if m["role"] == "tool"}
        if len(self.trace) == 3 and "fixed" not in rows:
            return _batch(("retry", "read", '{"path":"west.txt"}'))
        values = [int(n) for row in rows.values() for n in re.findall(r"queue=(\d+)", row)]
        return {"content": str(sum(values)) if len(values) == 3 else "证据不足"}


@pytest.mark.perf
def test_dispatch_recovery(tmp_path):
    data = tmp_path / "data"
    work = tmp_path / "work"
    data.mkdir()
    work.mkdir()
    for name, value in [("east", 13), ("west", 42), ("north", 27)]:
        write_text_keep_eol(work / f"{name}.txt", f"queue={value}")
    scenario = _Recovery()
    with endpoint() as server:
        server.scenario = scenario
        process = subprocess.run(
            [
                sys.executable,
                str(ROOT / "cli.py"),
                "chat",
                "-w",
                str(work),
                "-z",
                "-",
                "--jsonl",
                "--model",
                "local-test",
                "--api-base",
                server.url,
                "--api-key",
                "local-test",
            ],
            env={**environment(data), "AST_GUARD_DISK_CACHE": "0"},
            cwd=work,
            text=True,
            encoding="utf-8",
            input="核对各区域队列的总数，只回复数字。",
            capture_output=True,
            timeout=90,
        )
    assert process.returncode == 0 and not scenario.failure, (scenario.failure, process.stderr[-1000:])
    events = [json.loads(line) for line in process.stdout.splitlines()]
    assert events[-1]["type"] == "turn.completed" and events[-1]["content"].strip() == "82"
    assert (work / "west.txt").read_bytes() == b"queue=42"
    assert len(scenario.trace) == 3
    for request, ids in zip(
        scenario.trace,
        ([], ["east", "empty", "broken", "north"], ["east", "empty", "broken", "north", "fixed"]),
        strict=True,
    ):
        rows = [m for m in request if m["role"] == "tool"]
        assert [m["tool_call_id"] for m in rows] == ids
        calls = [call for m in request for call in m.get("tool_calls", [])]
        assert [call["id"] for call in calls] == ids
    results = {m["tool_call_id"]: m["content"] for m in rows}
    assert "path" in results["empty"] and "未执行" in results["broken"]
    assert "partial" not in results["broken"]
    assert "queue=13" in results["east"] and "queue=27" in results["north"]
    assert "queue=42" in results["fixed"]
    assert json.loads(calls[-1]["function"]["arguments"]) == {"path": "west.txt"}
