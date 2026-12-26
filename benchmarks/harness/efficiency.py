"""单题完整计时。仅显式 --live 才访问付费接口，使用新进程和独立临时数据目录。"""

import argparse
import io
import json
import os
import re
import sys
import tempfile
import time
from contextlib import redirect_stdout
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace

from benchmarks.harness.local_model import endpoint, require
from tools.eol_guard import write_text_keep_eol

FILES = {
    "east.txt": "queue=13\nlimit=210\n",
    "west.txt": "queue=42\nlimit=310\n",
    "north.txt": "queue=27\nlimit=245\n",
    "config.ini": "[worker]\nretries=3\ntimeout=12\n",
    "routes.txt": "".join(f"task-{i:04d} -> zone-{(i * 73 + 29) % 941:03d}\n" for i in range(1200)),
}
CASES = {
    "answer": ("总计 384 条，已完成 215 条。还剩多少？只回复整数。", "169"),
    "read": ("读取 config.ini，告诉我 worker 的 timeout 配置值，只回复整数。", "12"),
    "parallel": ("读取 east.txt、west.txt、north.txt，计算 queue 总和，只回复整数。", "82"),
    "search": ("只用 grep 工具在 routes.txt 里查找 task-0897 对应的 zone，只返回完整的 zone 编号（含 zone-）。", "zone-581"),
    "edit": ("把 config.ini 中 worker 的 retries 从 3 改为 5，保持其他内容不变，完成后只回复 OK。", "OK"),
}


class Trial:
    failure = ""

    def __init__(self, base, case, model, client):
        self.base = base
        self.case = case
        self.model = model
        self.client = client
        self.rounds = []
        self.results = []
        self.transport = import_module("plugins.system-transports.transports.anthropic_messages")

    def reply(self, body):
        require(len(self.rounds) < 7 and not self.failure, self.failure or "超出轮数")
        text = json.dumps(body["messages"], ensure_ascii=False)
        text = text.replace(str(self.base), "/sandbox")
        if sys.platform == "darwin" and str(self.base).startswith("/private/"):
            text = text.replace(str(self.base)[8:], "/sandbox")
        require(str(Path.home()) not in text and "/Users/" not in text, "检测到本机目录")
        system, messages = self.transport.build_anthropic_messages(json.loads(text))
        tools = self.transport.build_anthropic_tools(body["tools"])
        self.results = [str(m["content"]) for m in body["messages"] if m["role"] == "tool"]
        start = time.monotonic()
        if self.client:
            response = self.client.post(
                "messages", json=dict(model=self.model, system=system, messages=messages, tools=tools, max_tokens=1024)
            )
            if response.status_code == 429:
                raise RuntimeError(f"429 rate limit, retry-after {response.headers.get('retry-after', 'unknown')}")
            require(response.is_success, f"HTTP {response.status_code}")
            data = response.json()
            require(data["model"] == self.model, "返回模型不符")
            require(data["stop_reason"] != "max_tokens", "输出超限")
            usage = self.transport._usage_from_anthropic(data["usage"])
            blocks = data["content"]
        else:
            blocks = self.replay()
            usage = {}
        self.rounds.append(
            dict(
                system=len(system),
                tools=len(json.dumps(tools, ensure_ascii=False)),
                input=usage.get("prompt_tokens"),
                cached=usage.get("prompt_tokens_details", {}).get("cached_tokens"),
                output=usage.get("completion_tokens"),
                seconds=round(time.monotonic() - start, 3),
            )
        )
        delta = {"content": "".join(b["text"] for b in blocks if b["type"] == "text")}
        for block in blocks:
            if block["type"] != "tool_use":
                continue
            name, args = block["name"], block["input"]
            # 禁止任意命令、目录遍历、外部写入或经中转工具绕过限制。
            path = args.get("path", ".")
            if "path" in args and isinstance(path, str):
                path = path.removeprefix("/sandbox/work/").removeprefix("./")
                args["path"] = path
            allowed = (
                (name == "read" and path in FILES)
                or (name == "grep" and path in (".", "routes.txt") and not args.get("include_hidden"))
                or (name in ("edit", "multi_edit", "write") and path == "config.ini" and self.case == "edit")
            )
            require(allowed and not args.get("file_path"), f"调用超出题目白名单 {name}")
            calls = delta.setdefault("tool_calls", [])
            calls.append(
                dict(
                    index=len(calls),
                    id=block["id"],
                    type="function",
                    function=dict(name=name, arguments=json.dumps(args)),
                )
            )
        return delta

    def replay(self):
        if not self.results and self.case != "answer":
            names = ["config.ini"] if self.case != "parallel" else ["east.txt", "west.txt", "north.txt"]
            if self.case == "search":
                return [dict(type="tool_use", id="s", name="grep", input=dict(pattern="task-0897", include="routes.txt"))]
            return [dict(type="tool_use", id=f"r{i}", name="read", input=dict(path=p)) for i, p in enumerate(names)]
        if len(self.results) == 1 and self.case == "edit":
            args = dict(path="config.ini", oldString="retries=3", newString="retries=5", description="更新重试次数")
            return [dict(type="tool_use", id="e", name="edit", input=args)]
        if self.case == "edit" and len(self.rounds) > 2:
            return [dict(type="text", text="")]
        return [dict(type="text", text=CASES[self.case][1])]


def run(base, case, model, client):
    data = base / "data"
    work = base / "work"
    data.mkdir()
    work.mkdir()
    os.chdir(work)
    os.environ.update(
        DRIFOX_DATA_DIR=str(data),
        QT_QPA_PLATFORM="offscreen",
        DRIFOX_NO_CODEBUDDY_REFRESH="1",
        DRIFOX_SERVO_SWEEP="0",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        USER="tester",
        LOGNAME="tester",
        USERNAME="tester",
        NO_PROXY="127.0.0.1,localhost",
    )
    for name, value in FILES.items():
        write_text_keep_eol(work / name, value)
    from loguru import logger
    from PyQt5.QtWidgets import QApplication

    from app.cli import _init_headless_backend
    from app.cli_oneshot import run_oneshot

    logger.remove()
    app = QApplication([])
    trial = Trial(base, case, model, client)
    task, expected = CASES[case]
    with endpoint() as server:
        server.scenario = trial
        backend = _init_headless_backend(
            str(work), model_override="local-test", api_base_override=server.url, api_key_override="local-test"
        )
        args = SimpleNamespace(
            oneshot=task, output_schema=None, output=io.StringIO(), resume=None, fork=None,
            json=False, jsonl=True, workdir=str(work),
        )
        start = time.monotonic()
        status = run_oneshot(backend, args)
        elapsed = time.monotonic() - start
        events = [json.loads(line) for line in args.output.getvalue().splitlines()]
        app.processEvents()
    final = re.sub(r"<(plan|ask)>.*?</\1>", "", events[-1].get("content", ""), flags=re.S).strip()
    wanted = FILES["config.ini"].replace("retries=3", "retries=5") if case == "edit" else FILES["config.ini"]
    calls = [e for e in events if e["type"] == "tool.started"]
    results = [e for e in events if e["type"] == "tool.finished"]
    evidence = "\n".join(trial.results)
    facts = {
        "answer": (),
        "read": ("timeout=12",),
        "parallel": ("queue=13", "queue=42", "queue=27"),
        "search": ("task-0897 -> zone-581",),
        "edit": (),
    }
    names = [e["name"] for e in calls]
    verified = (
        status == 0 and not trial.failure and final == expected
        and all((work / k).read_text() == v for k, v in {**FILES, "config.ini": wanted}.items())
        and sorted(e["call_id"] for e in calls) == sorted(e["call_id"] for e in results)
        and all(e["success"] for e in results)
        and all(term in evidence for term in facts[case])
        and (case != "search" or set(names) == {"grep"})
        and (case != "answer" or not names)
    )
    return dict(
        case=case, model=model if client else "replay", passed=verified, calls=names,
        seconds=round(elapsed, 3), rounds=trial.rounds, failure=trial.failure[:100],
    )


if __name__ == "__main__":
    import httpx

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=CASES)
    parser.add_argument("--model", default="MiniMax-M3.1-Flash")
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    client = None
    if args.live:
        url = os.environ["ANTHROPIC_BASE_URL"].rstrip("/") + "/v1/"
        require(url.startswith("https://"), "只允许 HTTPS")
        headers = {"x-api-key": os.environ.pop("ANTHROPIC_API_KEY"), "anthropic-version": "2023-06-01"}
        client = httpx.Client(base_url=url, headers=headers, timeout=45, follow_redirects=False)
    with tempfile.TemporaryDirectory() as tmp, redirect_stdout(sys.stderr):
        result = run(Path(tmp).resolve(), args.case, args.model, client)
    print(json.dumps(result, ensure_ascii=False), flush=True)
    sys.exit(0 if result["passed"] else 1)
