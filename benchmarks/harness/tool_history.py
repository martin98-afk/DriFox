"""本地长任务对照。真实 CLI、文件读取、SQLite 与请求序列，模型和摘要由回环端点模拟。"""

import argparse
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from benchmarks.harness.local_model import Scenario, check_events, endpoint, marker, require
from benchmarks.harness.reliability import ROOT, environment
from benchmarks.harness.resident import prepare
from tools.eol_guard import write_text_keep_eol as write


class HistoryTask(Scenario):
    def __init__(self, count, tokenizer):
        super().__init__("history", count)
        self.tokenizer = tokenizer
        self.json_tokens = 0
        self.model_bytes = 0
        self.summary_bytes = 0
        self.largest = 0
        self.outputs = 0
        self.proof = "record-84291"

    def reply(self, body):
        messages = body["messages"]
        wire = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
        # 每次模型请求都要能找回首个结果中的证据。摘要端只能转录收到的内容。
        if self.step:
            require(self.proof.encode() in wire, f"第 {self.step} 步丢失首个结果")
        if not body.get("tools"):
            self.summaries += 1
            self.summary_bytes += len(wire)
            response = {"content": f"首次读取的记录编号为 {self.proof}。"}
        else:
            require("task-781" in str(messages), "用户要求已丢失")
            calls = [call["id"] for msg in messages for call in msg.get("tool_calls", [])]
            results = [msg["tool_call_id"] for msg in messages if msg.get("role") == "tool"]
            require(calls == results, f"第 {self.step} 步工具调用和结果未配对")
            self.model_bytes += len(wire)
            self.largest = max(self.largest, len(wire))
            response = super().reply(body)
        answer = json.dumps(response, ensure_ascii=False, separators=(",", ":"))
        self.outputs += len(answer.encode())
        if self.tokenizer:
            self.json_tokens += len(self.tokenizer.encode_ordinary(wire.decode()))
            self.json_tokens += len(self.tokenizer.encode_ordinary(answer))
        return response


def measure(count, limit, tokenizer=None):
    with tempfile.TemporaryDirectory() as tmp, endpoint() as server:
        root = Path(tmp).resolve()
        work = root / "work"
        data = root / "data"
        prepare(work, count)
        plugin = data / "plugin_data" / "system-context"
        plugin.mkdir(parents=True)
        write(
            plugin / "config.json", json.dumps({"codex_tool_history_tokens": str(limit), "codex_model_summary": True})
        )
        config = {"模型名称": "local-test", "最大Token": 1_000_000}
        write(data / "app.config", json.dumps({"LLM": {"SelectedModel": "probe", "SavedProviders": {"probe": config}}}))
        server.scenario = task = HistoryTask(count, tokenizer)
        for i in range(count):
            lines = [f"component_{i}_{j} = {i * j}  # local diagnostic sample" for j in range(160)]
            first = task.proof if i == 0 else marker(i)
            write(work / f"r{i}.txt", first + "\n" + "\n".join(lines) + "\n" + marker(i))
        cmd = [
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
        ]
        start = time.monotonic()
        result = subprocess.run(
            cmd, input="task-781", cwd=work, env=environment(data), capture_output=True, text=True, timeout=240
        )
        elapsed = time.monotonic() - start
        require(not task.failure, task.failure)
        require(result.returncode == 0, result.stderr[-500:])
        events = [json.loads(line) for line in result.stdout.splitlines()]
        check_events(events, task)
        require(task.step == count and task.requests == count + 1, "任务提前结束")
        return {
            "limit": limit,
            "reads": task.step,
            "requests": task.requests,
            "summaries": task.summaries,
            "prompt_bytes": task.model_bytes,
            "summary_bytes": task.summary_bytes,
            "response_bytes": task.outputs,
            "total_bytes": task.model_bytes + task.summary_bytes + task.outputs,
            "peak_request_bytes": task.largest,
            # 计数会显著拖慢模拟服务器，单独运行，不与计时结果混用。
            "loopback_seconds": None if tokenizer else round(elapsed, 3),
            "json_tokens": task.json_tokens if tokenizer else None,
            "encoding": tokenizer.name if tokenizer else None,
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=128)
    parser.add_argument("--limits", type=int, nargs="+", default=[0, 65536])
    parser.add_argument("--encoding", help="可选 tiktoken 编码。统计请求和响应的紧凑 JSON，非服务端计费量")
    args = parser.parse_args()
    tokenizer = None
    if args.encoding:
        import tiktoken

        tokenizer = tiktoken.get_encoding(args.encoding)
    for limit in args.limits:
        print(json.dumps(measure(args.rounds, limit, tokenizer)), flush=True)
