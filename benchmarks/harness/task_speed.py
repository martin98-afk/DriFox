"""隔离的端到端耗时测量。显式 --live 才调用已配置的 Anthropic Messages 模型。"""

import argparse
import io
import json
import os
import random
import subprocess
import sys
import tempfile
import time
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tools.eol_guard import write_text_keep_eol as write

CASES = ("direct", "lookup", "merge", "find", "edit", "report")


def fixture(case, seed):
    rng = random.Random(seed)
    codes = [f"R{rng.randrange(100000, 999999)}" for _ in range(3)]
    sources = {f"{name}.txt": f"code={code}\n" for name, code in zip(("a", "b", "c"), codes)}
    combined = "/".join(codes)
    if case == "direct":
        return "17 × 23 是多少？只给数字。", {}, "391", {}
    if case == "lookup":
        return "查 a.txt 的 code，只回复它的值。", sources, codes[0], {}
    if case == "merge":
        return "按 a.txt、b.txt、c.txt 的顺序读出三个 code，答案用 / 连接，只给结果。", sources, combined, {}
    if case == "find":
        files = {f"node_{i}.cfg": f"state=staged\nid={i}\n" for i in range(16)}
        files[f"node_{rng.randrange(16)}.cfg"] = f"state=active id={codes[0]}\n"
        return "在当前目录的 .cfg 文件中找 state=active 对应的 id，只回 id 值。", files, codes[0], {}
    if case == "edit":
        old = f"ref={codes[0]}\nretry=2\ntimeout=60\n"
        return (
            "把 config.ini 中的 retry 改成 5，其他内容保持不变，完成后只回复 OK。",
            {"config.ini": old},
            "OK",
            {"config.ini": old.replace("retry=2", "retry=5")},
        )
    if case == "report":
        return (
            "将 a.txt、b.txt、c.txt 的 code 值按顺序用 / 连接写入 report.txt（只写这一行），完成后只回复 OK。",
            sources,
            "OK",
            {"report.txt": combined},
        )
    raise ValueError(case)


def run_task(model, case, seed, root):
    work = root / "work"
    data = root / "data"
    work.mkdir()
    data.mkdir()
    prompt, files, answer, expected = fixture(case, seed)
    os.chdir(work)
    for name, value in files.items():
        write(work / name, value)
    cfg = {"认证方式": "anthropic", "温度": 0.1, "最大循环轮数": 8, "最大输出": 2048, "最大Token": 128000}
    write(data / "app.config", json.dumps({"LLM": {"SelectedModel": "test", "SavedProviders": {"test": cfg}}}))
    os.environ.update(
        DRIFOX_DATA_DIR=str(data), QT_QPA_PLATFORM="offscreen", DRIFOX_NO_CODEBUDDY_REFRESH="1", DRIFOX_SERVO_SWEEP="0",
        LOGNAME="tester", USER="tester", USERNAME="tester", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
    )
    from loguru import logger
    from PyQt5.QtWidgets import QApplication

    from app.cli import _init_headless_backend
    from app.cli_oneshot import run_oneshot
    from app.plugins.registries.transport_registry import TransportRegistry
    from app.tools.result import ToolResult

    logger.remove()
    app = QApplication([])
    backend = _init_headless_backend(
        str(work), model_override=model, api_base_override="http://127.0.0.1:1", api_key_override="local-only"
    )
    transport = TransportRegistry.get_instance().resolve("anthropic_messages")
    if not backend or not transport or transport.id != "anthropic_messages":
        raise RuntimeError("未加载测试通道")
    create = transport.create_stream
    execute = backend.tool_executor.execute
    calls, requests = [], []
    url, key = os.environ["ANTHROPIC_BASE_URL"], os.environ["ANTHROPIC_API_KEY"]

    def measured(config, messages, **kwargs):
        # 对外仅发送合成任务和内置提示，移除临时目录、真实用户名。密钥只在发请求时传给指定协议。
        def clean(value):
            if isinstance(value, str):
                return value.replace(str(root), "/synthetic").replace(str(Path.home()), "/home/tester")
            if isinstance(value, list):
                return [clean(v) for v in value]
            if isinstance(value, dict):
                return {k: clean(v) for k, v in value.items()}
            return value

        row = {"tools": len(kwargs.get("tools") or [])}
        requests.append(row)
        start = time.perf_counter()
        kwargs["auth_headers"] = None
        for field in ("api_messages", "tools"):
            if field in kwargs:
                kwargs[field] = clean(kwargs[field])
        stream = create({**config, "API_URL": url, "API_KEY": key}, clean(messages), **kwargs)
        events = stream._events

        def observe():
            for event in events:
                if event.type == "usage":
                    row.update(event.usage)
                yield event
            row["seconds"] = round(time.perf_counter() - start, 3)

        stream._events = observe()
        return stream

    def restricted(tool_name, args, **kwargs):
        name = str(args.get("path", "."))
        target = (work / name).resolve()
        allowed = (
            (tool_name == "read" and target.parent == work and target.name in files.keys() | expected.keys())
            or (tool_name in ("edit", "multi_edit", "write") and target.parent == work and target.name in expected)
            or (tool_name in ("grep", "glob", "list") and target == work)
            or (tool_name == "programmatic" and not args.get("script"))
            or tool_name in ("todoread", "todowrite", "tool_search")
        )
        calls.append(tool_name if allowed else f"blocked:{tool_name}")
        if not allowed:
            return ToolResult(False, error="仅允许操作本题相关文件，禁止外部操作")
        return execute(tool_name, args, **kwargs)

    args = SimpleNamespace(
        oneshot=prompt, output_schema=None, output=io.StringIO(), resume=None, fork=None,
        json=False, jsonl=True, workdir=str(work),
    )
    with patch.object(transport, "create_stream", measured), patch.object(backend.tool_executor, "execute", restricted):
        start = time.perf_counter()
        status = run_oneshot(backend, args)
        seconds = time.perf_counter() - start
    app.processEvents()
    final = json.loads(args.output.getvalue().splitlines()[-1])
    correct = final.get("content", "").strip() == answer
    for name, value in {**files, **expected}.items():
        target = work / name
        actual = target.read_text(encoding="utf-8") if target.is_file() else None
        correct &= actual == value or (name == "report.txt" and actual == value + "\n")
    metered = bool(requests) and all(t.get("prompt_tokens") and t.get("completion_tokens") for t in requests)
    return {
        "model": model, "case": case, "seed": seed, "passed": status == 0 and correct, "metered": metered,
        "seconds": round(seconds, 3), "tokens": sum(r.get("total_tokens", 0) for r in requests),
        "output_tokens": sum(r.get("completion_tokens", 0) for r in requests), "calls": calls, "requests": requests,
        "terminal": final.get("reason", final["type"]),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--model", default="MiniMax-M2.5")
    parser.add_argument("--case", choices=CASES, action="append")
    parser.add_argument("--seed", type=int, default=13)
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not os.getenv("ANTHROPIC_API_KEY") or not os.getenv("ANTHROPIC_BASE_URL", "").startswith("https://"):
        parser.error("需要配对的 HTTPS 接口 ANTHROPIC_BASE_URL 和 ANTHROPIC_API_KEY")
    if args.worker:
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(sys.stderr):
            row = run_task(args.model, args.case[0], args.seed, Path(tmp).resolve())
            print(json.dumps(row), file=sys.__stdout__, flush=True)
        return 0
    passed = True
    for seed in range(args.seed, args.seed + args.repeat):
        for case in args.case or CASES:
            cmd = [
                sys.executable, "-m", "benchmarks.harness.task_speed", "--live", "--worker",
                "--model", args.model, "--seed", str(seed), "--case", case,
            ]
            try:
                proc = subprocess.run(cmd, capture_output=True, timeout=180, text=True, check=True)
                row = json.loads(proc.stdout)
            except (subprocess.SubprocessError, ValueError) as exc:
                row = dict(model=args.model, seed=seed, case=case, passed=False, terminal=type(exc).__name__)
            print(json.dumps(row), flush=True)
            passed &= row["passed"] and row.get("metered", False)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
