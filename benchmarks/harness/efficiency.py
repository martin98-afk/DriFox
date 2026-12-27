"""单题完整计时。仅显式 --live 才访问付费接口，使用新进程和独立临时数据目录。"""

import argparse
import io
import json
import os
import re
import sys
import tempfile
import time
from contextlib import chdir, redirect_stdout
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
    "rates.py": (
        "def base_fee():\n    return 371\n\n"
        + "".join(f"def price_{i}():\n    return {1000 + i}\n\n" for i in range(400))
        + "def rush_fee():\n    return 218\n"
    ),
    "routes.txt": "".join(f"task-{i:04d} -> zone-{(i * 73 + 29) % 941:03d}\n" for i in range(1200)),
}
CASES = {
    "answer": ("总计 384 条，已完成 215 条。还剩多少？只回复整数。", "169"),
    "read": ("读取 config.ini，告诉我 worker 的 timeout 配置值，只回复整数。", "12"),
    "compare": ("Compare east.txt, west.txt, and north.txt. Return only the largest queue value.", "42"),
    "parallel": ("读取 east.txt、west.txt、north.txt，计算 queue 总和，只回复整数。", "82"),
    "symbols": ("读取 rates.py 中的 `base_fee` 和 `rush_fee` 两个函数，计算它们返回值之和，只回复整数。", "589"),
    "search": (
        "只用 grep 工具在 routes.txt 里查找 task-0897 对应的 zone，只返回完整的 zone 编号（含 zone-）。",
        "zone-581",
    ),
    "edit": ("把 config.ini 中 worker 的 retries 从 3 改为 5，保持其他内容不变，完成后只回复 OK。", "OK"),
}


def _chat_blocks(data):
    choice = data["choices"][0]
    require(choice["finish_reason"] in ("stop", "tool_calls"), "模型未正常结束")
    message = choice["message"]
    blocks = [{"type": "text", "text": message.get("content") or ""}]
    for call in message.get("tool_calls") or []:
        fn = call["function"]
        args = json.loads(fn["arguments"])
        require(isinstance(args, dict), "工具参数必须是对象")
        blocks.append(dict(type="tool_use", id=call["id"], name=fn["name"], input=args))
    return blocks


def _opencode_client(model, key):
    import httpx

    require(re.fullmatch(r"[a-z0-9][a-z0-9.-]*-free", model), "仅支持 -free 模型名")
    require(not key.startswith("enc:"), "请提供已解锁的 OpenCode API Key")
    headers = {"Authorization": "Bearer " + key} if key else {}
    url = "https://opencode.ai/inference/openai/v1/" if key else "https://opencode.ai/zen/v1/"
    return httpx.Client(base_url=url, headers=headers, timeout=45, follow_redirects=False)


class Trial:
    def __init__(self, base, case, model, client, *, tokenizer=None, opencode=False, max_requests=7):
        self.opencode = opencode
        self.max_requests = max_requests
        self.failure = ""
        self.tokenizer = tokenizer
        self.requests = 0
        self.base = base
        self.case = case
        self.model = model
        self.client = client
        self.rounds = []
        self.results = []
        self.saw_cleanup = False
        self.returned_answer = False
        self.transport = import_module("plugins.system-transports.transports.anthropic_messages")

    def reply(self, body):
        require(len(self.rounds) < 7 and not self.failure, self.failure or "超出轮数")
        text = json.dumps([body["messages"], body["tools"]], ensure_ascii=False)
        text = text.replace(str(self.base), "/sandbox")
        if sys.platform == "darwin" and str(self.base).startswith("/private/"):
            text = text.replace(str(self.base)[8:], "/sandbox")
        require(str(Path.home()) not in text and "/Users/" not in text, "检测到本机目录")
        raw_messages, raw_tools = json.loads(text)
        system, messages = self.transport.build_anthropic_messages(raw_messages)
        self.saw_cleanup |= "交付前核对" in str(messages)
        tools = self.transport.build_anthropic_tools(raw_tools)
        self.results = [str(m["content"]) for m in body["messages"] if m["role"] == "tool"]
        payload = dict(model=self.model, system=system, messages=messages, tools=tools, max_tokens=1024)
        if self.opencode:
            tools = raw_tools
            payload = dict(model=self.model, messages=raw_messages, tools=tools, max_tokens=1024)
        start = time.monotonic()
        returned_model = None
        if self.client is not None:
            require(self.requests < self.max_requests, "超出模型请求上限")
            self.requests += 1
        if self.client is not None and hasattr(self.client, "decide"):
            blocks, usage = self.client.decide(payload, self.requests)
        elif self.client is not None:
            response = self.client.post("chat/completions" if self.opencode else "messages", json=payload)
            if response.status_code == 429:
                raise RuntimeError(f"429 rate limit, retry-after {response.headers.get('retry-after', 'unknown')}")
            require(response.is_success, f"HTTP {response.status_code}")
            data = response.json()
            if self.opencode:
                # 免费路由可能回报上游模型 ID，逐轮记录以便核对两版是否可比。
                returned_model = data["model"]
                blocks = _chat_blocks(data)
                usage = data["usage"]
            else:
                require(data["model"] == self.model, "返回模型不符")
                require(data["stop_reason"] != "max_tokens", "输出超限")
                usage = self.transport._usage_from_anthropic(data["usage"])
                blocks = data["content"]
            require(usage["prompt_tokens"] > 0 and usage["completion_tokens"] > 0, "供应商缺少用量")
        else:
            blocks = self.replay()
            usage = {}
        self.rounds.append(
            dict(
                system=len(system),
                tools=len(json.dumps(tools, ensure_ascii=False)),
                input=usage.get("prompt_tokens"),
                cached=(usage.get("prompt_tokens_details") or {}).get("cached_tokens"),
                output=usage.get("completion_tokens"),
                seconds=round(time.monotonic() - start, 3),
            )
        )
        if returned_model:
            self.rounds[-1]["returned_model"] = returned_model
        if self.tokenizer is not None:
            # 计数放在请求计时之外，和真实接口用量分列。工具定义已经计入完整请求。
            def count(value):
                wire = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
                return len(self.tokenizer.encode_ordinary(wire))

            self.rounds[-1].update(
                encoding=self.tokenizer.name, request_json_tokens=count(payload), tools_json_tokens=count(tools)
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
                or (
                    name == "grep"
                    and path in (".", "rates.py" if self.case == "symbols" else "routes.txt")
                    and not args.get("include_hidden")
                )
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
        """根据已交付的结果回放下一步，正确性由调用者独立核对。"""
        if not self.results and self.case != "answer":
            if self.case == "symbols":
                args = dict(path="rates.py", mode="symbols", symbols=["base_fee", "rush_fee"])
                return [dict(type="tool_use", id="symbols", name="read", input=args)]
            names = (
                ["config.ini"] if self.case not in ("parallel", "compare") else ["east.txt", "west.txt", "north.txt"]
            )
            if self.case == "search":
                return [
                    dict(type="tool_use", id="s", name="grep", input=dict(pattern="task-0897", include="routes.txt"))
                ]
            return [dict(type="tool_use", id=f"r{i}", name="read", input=dict(path=p)) for i, p in enumerate(names)]
        if len(self.results) == 1 and self.case == "edit":
            args = dict(path="config.ini", oldString="retries=3", newString="retries=5", description="更新重试次数")
            return [dict(type="tool_use", id="e", name="edit", input=args)]
        if self.case == "edit" and self.returned_answer:
            return [dict(type="text", text="<ask>查看改动？</ask>")]
        self.returned_answer = True
        return [dict(type="text", text=CASES[self.case][1])]


def run(base, case, model, client, *, tokenizer=None, opencode=False, max_requests=7):
    data = base / "data"
    work = base / "work"
    data.mkdir()
    os.environ.update(
        DRIFOX_DATA_DIR=str(data),
        # 每个任务独占临时数据目录，不跨进程复用，避免延迟落盘在清理时重建目录。
        AST_GUARD_DISK_CACHE="0",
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

    from plugins.cli.entry import _init_headless_backend
    from plugins.cli.cli_oneshot import run_oneshot

    logger.remove()
    app = QApplication([])
    trial = Trial(base, case, model, client, tokenizer=tokenizer, opencode=opencode, max_requests=max_requests)
    task, expected = CASES[case]
    with endpoint() as server:
        server.scenario = trial
        backend = _init_headless_backend(
            str(work), model_override="local-test", api_base_override=server.url, api_key_override="local-test"
        )
        args = SimpleNamespace(
            oneshot=task,
            output_schema=None,
            output=io.StringIO(),
            resume=None,
            fork=None,
            json=False,
            jsonl=True,
            workdir=str(work),
        )
        start = time.monotonic()
        status = run_oneshot(backend, args)
        elapsed = time.monotonic() - start
        events = [json.loads(line) for line in args.output.getvalue().splitlines()]
        app.processEvents()
    reply = (events[-1].get("content") or "").strip()
    final = re.sub(r"<(plan|ask)>.*?</\1>", "", reply, flags=re.S).strip()
    wanted = FILES["config.ini"].replace("retries=3", "retries=5") if case == "edit" else FILES["config.ini"]
    calls = [e for e in events if e["type"] == "tool.started"]
    results = [e for e in events if e["type"] == "tool.finished"]
    evidence = "\n".join(trial.results)
    facts = {
        "answer": (),
        "read": ("timeout=12",),
        "compare": ("queue=13", "queue=42", "queue=27"),
        "parallel": ("queue=13", "queue=42", "queue=27"),
        "symbols": ("return 371", "return 218", "def base_fee()", "def rush_fee()"),
        "search": ("task-0897 -> zone-581",),
        "edit": (),
    }
    # 同一 ID 在流式收参、正式派发时都可能发出 started，实际完成必须恰好一次。
    names = [e["name"] for e in results]
    files_ok = all(
        (work / k).is_file() and (work / k).read_bytes() == v.encode()
        for k, v in {**FILES, "config.ini": wanted}.items()
    )
    evidence_ok = all(term in evidence for term in facts[case])
    verified = (
        status == 0
        and events[-1]["type"] == "turn.completed"
        and not trial.failure
        and final == expected
        and files_ok
        and sorted({e["call_id"] for e in calls}) == sorted(e["call_id"] for e in results)
        and all(e["success"] for e in results)
        and evidence_ok
        and (case != "search" or set(names) == {"grep"})
        and (case != "answer" or not names)
    )
    return dict(
        case=case,
        model=model if client else "replay",
        passed=verified,
        strict_passed=verified and reply == expected,
        files_ok=files_ok,
        evidence_ok=evidence_ok,
        calls=names,
        seconds=None if tokenizer is not None else round(elapsed, 3),
        requests=trial.requests if client else len(trial.rounds),
        rounds=trial.rounds,
        failure=trial.failure[:100],
        cleanup_before_answer=trial.saw_cleanup,
        tokens=sum(r["input"] + r["output"] for r in trial.rounds) if client and trial.rounds else None,
    )


if __name__ == "__main__":
    import httpx

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=CASES)
    parser.add_argument("--model", default="MiniMax-M3.1-Flash")
    provider = parser.add_mutually_exclusive_group()
    provider.add_argument("--live", action="store_true")
    provider.add_argument("--opencode-cli-free", metavar="MODEL", help="用隔离的 OpenCode CLI 做单步 JSON 决策")
    provider.add_argument("--opencode-free", metavar="MODEL", help="仅允许显式选择 OpenCode 的 -free 路由")
    parser.add_argument("--max-requests", type=int, choices=range(1, 8), default=7)
    parser.add_argument("--encoding", help="用 tiktoken 统计紧凑请求 JSON，计数时不报告整题耗时")
    args = parser.parse_args()
    tokenizer = None
    if args.encoding:
        import tiktoken

        tokenizer = tiktoken.get_encoding(args.encoding)
    client = None
    if args.opencode_cli_free is not None:
        from benchmarks.harness.opencode_cli import FreeCLI

        client = FreeCLI(args.opencode_cli_free)
        args.model = client.model
    elif args.opencode_free is not None:
        args.model = args.opencode_free
        client = _opencode_client(args.model, os.environ.pop("OPENCODE_API_KEY", "").strip())
    elif args.live:
        url = os.environ["ANTHROPIC_BASE_URL"].rstrip("/") + "/v1/"
        require(url.startswith("https://"), "只允许 HTTPS")
        headers = {"x-api-key": os.environ.pop("ANTHROPIC_API_KEY"), "anthropic-version": "2023-06-01"}
        client = httpx.Client(base_url=url, headers=headers, timeout=45, follow_redirects=False)
    with tempfile.TemporaryDirectory() as tmp, redirect_stdout(sys.stderr):
        base = Path(tmp).resolve()
        (base / "work").mkdir()
        with chdir(base / "work"):
            try:
                result = run(
                    base,
                    args.case,
                    args.model,
                    client,
                    tokenizer=tokenizer,
                    opencode=args.opencode_free is not None,
                    max_requests=args.max_requests,
                )
            finally:
                # 插件字节码会延迟写盘。等待正在进行的写入，避免临时目录在清理时被重新创建。
                from plugins.extension_host.loaders import _code_cache

                _code_cache.flush()
                if client is not None:
                    client.close()
    print(json.dumps(result, ensure_ascii=False), flush=True)
    sys.exit(0 if result["passed"] else 1)
