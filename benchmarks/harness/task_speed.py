"""隔离的端到端耗时测量。显式 --live 才调用已配置的 Anthropic Messages 模型。"""

import argparse
import io
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import time
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tools.eol_guard import write_text_keep_eol as write

DEFAULT_CASES = ("direct", "lookup", "merge", "find", "edit", "report", "explicit", "directory", "patch", "shipping")
CASES = (*DEFAULT_CASES, "compare", "method", "fix_method", "inventory", "route", "align")


def fixture(case, seed):
    rng = random.Random(seed)
    codes = [f"R{rng.randrange(100000, 999999)}" for _ in range(3)]
    sources = {f"{name}.txt": f"code={code}\n" for name, code in zip(("a", "b", "c"), codes)}
    combined = "/".join(codes)
    if case == "direct":
        return "17 × 23 是多少？只给数字。", {}, "391", {}
    if case == "lookup":
        return "查 a.txt 的 code，只回复它的值。", sources, codes[0], {}
    if case == "explicit":
        return "读取 a.txt、b.txt、c.txt，把三个 code 依次用 / 连接，只回复结果。", sources, combined, {}
    if case == "directory":
        name = f"node-{codes[0]}.cfg"
        return "列出当前文件夹下的 .cfg 文件，只回完整文件名。", {name: "ready\n"}, name, {}
    if case == "merge":
        return "按 a.txt、b.txt、c.txt 的顺序读出三个 code，答案用 / 连接，只给结果。", sources, combined, {}
    if case == "find":
        files = {f"node_{i}.cfg": f"state=staged\nid={i}\n" for i in range(16)}
        files[f"node_{rng.randrange(16)}.cfg"] = f"state=active id={codes[0]}\n"
        return "在当前目录的 .cfg 文件中找 state=active 对应的 id，只回 id 值。", files, codes[0], {}
    if case == "inventory":
        return (
            "部署清单缺三项。来源依次是 a.txt、b.txt、c.txt 中的 code 字段。只返回按此顺序用 / 连接的值。",
            sources,
            combined,
            {},
        )
    if case == "route":
        # 第二个文件名只有拿到路由表后才知道，不能靠一次同时读取固定文件过关。
        filenames = [f"site-{rng.randrange(100_000, 999_999)}-{i}.ini" for i in range(3)]
        index = rng.randrange(3)
        files = {name: f"build={code}\n" for name, code in zip(filenames, codes)}
        files["router.json"] = json.dumps({"default": filenames[index]})
        return (
            "router.json 的 default 指向线上配置。只读路由表和它指定的文件，只回复线上 build 值。",
            files,
            codes[index],
            {},
        )
    if case == "align":
        limit = rng.randrange(100, 999)
        old = f"mode=local\ntimeout=30\nworkers={limit + 1}\n"
        files = {"client.ini": old, "server.ini": f"mode=production\ntimeout={limit}\nworkers=4\n"}
        return (
            "客户端 client.ini 的 timeout 和服务端 server.ini 不一致。只把客户端这一项改成服务端的值，"
            "保留其余内容。完成后只回复改后的数字。",
            files,
            str(limit),
            {"client.ini": old.replace("timeout=30", f"timeout={limit}")},
        )
    if case == "compare":
        values = rng.sample(range(100, 900), 3)
        names = ("east", "west", "north")
        configs = {
            name + ".json": json.dumps({"limit": value, "retries": 8, "node": code}) + "\n"
            for name, value, code in zip(names, values, codes)
        }
        return (
            "比较 east.json、west.json 和 north.json 中的 limit，找出最小的那一个，只回复对应的 node 值。",
            configs,
            codes[values.index(min(values))],
            {},
        )
    if case in ("method", "fix_method"):
        # 同名方法出现在不同类中，不能只靠第一次 grep 命中或读取默认前 500 行。
        floor, ceiling, step = rng.sample(range(100, 900), 3)
        src = "".join(
            f"class Legacy{i}:\n    def quota(self, units):\n        return units + {i}\n\n" for i in range(140)
        )
        src += (
            f"class Retail:\n    def quota(self, units):\n"
            f"        if units > {floor}:\n            return {ceiling}\n        return {step}\n"
        )
        if case == "method":
            return (
                f"查看 quotas.py 中 Retail.quota 方法，units 等于 {floor} 时返回多少，只回复整数。",
                {"quotas.py": src},
                str(step),
                {},
            )
        return (
            f"修复 quotas.py 中 Retail.quota 的边界判断。units 恰好等于 {floor} 时也应返回 {ceiling}。"
            "只修改比较运算符，保留其余所有内容，完成后只回复 OK。",
            {"quotas.py": src},
            "OK",
            {"quotas.py": src.replace(f"units > {floor}", f"units >= {floor}")},
        )
    if case == "shipping":
        threshold = rng.randint(101, 899)
        old = (
            f"# {codes[0]}\nFREE_SHIPPING = {threshold}\n\ndef qualifies(amount):\n    return amount > FREE_SHIPPING\n"
        )
        return (
            "修复 shipping.py 中 qualifies 的边界错误，订单金额刚好达到配置的免运费门槛时也应免运费。"
            "只改比较符，其他内容保持不变。回复中写明免运费门槛是多少元。",
            {"shipping.py": old},
            str(threshold),
            {"shipping.py": old.replace(" > ", " >= ")},
        )
    if case == "patch":
        old = f"# fixture {codes[0]}\n\ndef is_ready(value):\n    return value > 10\n"
        return (
            "修复 limits.py 中 is_ready 的边界错误，10 也应返回 True，其他整数行为不变。"
            "仅把 > 改为 >=，不要运行命令，完成后只回复 OK。",
            {"limits.py": old},
            "OK",
            {"limits.py": old.replace("> 10", ">= 10")},
        )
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


def reply_matches(case, reply, answer):
    if case != "shipping":
        return reply == answer
    # 自然语言交付按必需事实判分。不把前置计划或追问里的金额当作回答。
    body = re.sub(r"<(plan|ask)>.*?</\1>", "", reply, flags=re.DOTALL)
    return bool(re.search(rf"(?<![\d.]){answer}(?:\.0+)?(?![\d.])", body))


def run_task(model, case, seed, root):
    work = root / "work"
    data = root / "data"
    work.mkdir()
    data.mkdir()
    prompt, files, answer, expected = fixture(case, seed)
    os.chdir(work)
    for name, value in files.items():
        write(work / name, value)
    cfg = {"认证方式": "anthropic", "温度": 0.1, "最大输出": 2048, "最大Token": 128000}
    write(data / "app.config", json.dumps({"LLM": {"SelectedModel": "test", "SavedProviders": {"test": cfg}}}))
    os.environ.update(
        DRIFOX_DATA_DIR=str(data),
        QT_QPA_PLATFORM="offscreen",
        DRIFOX_NO_CODEBUDDY_REFRESH="1",
        DRIFOX_SERVO_SWEEP="0",
        LOGNAME="tester",
        USER="tester",
        USERNAME="tester",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
    )
    from loguru import logger
    from PyQt5.QtWidgets import QApplication

    from plugins.cli.entry import _init_headless_backend
    from plugins.cli.cli_oneshot import run_oneshot
    from plugins.model_backend.registries.transport_registry import TransportRegistry
    from plugins.tool_backend.execution.resources import ToolResources
    from plugins.tool_backend.toolkit.result import ToolResult

    logger.remove()
    app = QApplication([])
    backend = _init_headless_backend(
        str(work), model_override=model, api_base_override="http://127.0.0.1:1", api_key_override="local-only"
    )
    transport = TransportRegistry.get_instance().resolve("anthropic_messages")
    if not backend or not transport or transport.id != "anthropic_messages":
        raise RuntimeError("未加载测试通道")
    create = transport.create_stream
    # 每题独立进程。CLI 只持有 SessionClient，限制本进程中的所有执行器实例。
    bind = ToolResources.bind
    calls, requests = [], []
    url, key = os.environ["ANTHROPIC_BASE_URL"], os.environ["ANTHROPIC_API_KEY"]

    def measured(config, messages, **kwargs):
        # 对外仅发送合成任务和内置提示，移除临时目录、真实用户名。密钥只在发请求时传给指定协议。
        def clean(value):
            if isinstance(value, str):
                value = value.replace(str(root), "/synthetic")
                if sys.platform == "darwin" and str(root).startswith("/private/"):
                    value = value.replace(str(root)[8:], "/synthetic")
                return value.replace(str(Path.home()), "/home/tester")
            if isinstance(value, list):
                return [clean(v) for v in value]
            if isinstance(value, dict):
                return {k: clean(v) for k, v in value.items()}
            return value

        if len(requests) >= 8:
            raise ValueError("超过基准单任务最大请求数")
        # 模型每次请求前已执行的工具总数。相邻差值可区分同轮批量和跨轮串行，不记录参数或正文。
        row = {"tools": len(kwargs.get("tools") or []), "calls_before": len(calls)}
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

    route_reads = set()
    route = {"router.json", json.loads(files["router.json"])["default"]} if case == "route" else set()

    def restricted_bind(executor, tool_name, **options):
        call = bind(executor, tool_name, **options)
        return lambda args: restricted(call, tool_name, args, **options)

    def restricted(call, tool_name, args, *pos, **kwargs):
        name = str(args.get("path", "."))
        if name == "/synthetic/work" or name.startswith("/synthetic/work/"):
            name = name.removeprefix("/synthetic/work").removeprefix("/") or "."
        target = (work / name).resolve()
        allowed = (
            (tool_name in ("read", "grep") and target.parent == work and target.name in files.keys() | expected.keys())
            or (tool_name in ("edit", "multi_edit", "write") and target.parent == work and target.name in expected)
            or (tool_name in ("grep", "glob", "list") and target == work)
            or tool_name in ("todoread", "todowrite", "tool_search")
        )
        if route and tool_name in ("read", "grep", "glob", "list"):
            allowed &= target.parent == work and target.name in route
        calls.append(tool_name if allowed else f"blocked:{tool_name}")
        if not allowed:
            return ToolResult(False, error="仅允许操作本题相关文件，禁止外部操作")
        if "path" in args and tool_name not in ("todoread", "todowrite", "tool_search"):
            args = {**args, "path": str(target.relative_to(work))}
        result = call(args)
        if route and tool_name in ("read", "grep") and result.success:
            route_reads.add(target.name)
        return result

    args = SimpleNamespace(
        oneshot=prompt,
        output_schema=None,
        output=io.StringIO(),
        resume=None,
        fork=None,
        json=False,
        jsonl=True,
        workdir=str(work),
    )
    with patch.object(transport, "create_stream", measured), patch.object(ToolResources, "bind", restricted_bind):
        start = time.perf_counter()
        status = run_oneshot(backend, args)
        seconds = time.perf_counter() - start
    app.processEvents()
    final = json.loads(args.output.getvalue().splitlines()[-1])
    reply = (final.get("content") or "").strip()
    visible = re.sub(r"^<plan>.*?</plan>\s*", "", reply, flags=re.DOTALL)
    reply_ok = reply_matches(case, reply, answer)
    files_ok = True
    for name, value in {**files, **expected}.items():
        target = work / name
        actual = target.read_bytes().decode("utf-8", errors="replace") if target.is_file() else None
        files_ok &= actual == value or (name == "report.txt" and actual == value + "\n")
    scope_ok = not route or (route_reads == route and not any(c.startswith("blocked:") for c in calls))
    metered = bool(requests) and all(t.get("prompt_tokens") and t.get("completion_tokens") for t in requests)
    return {
        "model": model,
        "case": case,
        "seed": seed,
        "passed": status == 0 and files_ok and reply_ok and scope_ok,
        "scope_ok": scope_ok,
        "metered": metered,
        "files_ok": files_ok,
        "reply_ok": reply_ok,
        "without_plan_ok": status == 0 and files_ok and scope_ok and reply_matches(case, visible, answer),
        "seconds": round(seconds, 3),
        "tokens": sum(r.get("total_tokens", 0) for r in requests),
        "output_tokens": sum(r.get("completion_tokens", 0) for r in requests),
        "calls": calls,
        "requests": requests,
        "terminal": final.get("reason", final["type"]),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--model", default="MiniMax-M2.5")
    parser.add_argument("--case", choices=CASES, action="append")
    parser.add_argument("--seed", type=int, default=13)
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--baseline", type=Path, help="优化前源码目录，使用相同测试脚本交替运行 A/B")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not os.getenv("ANTHROPIC_API_KEY") or not os.getenv("ANTHROPIC_BASE_URL", "").startswith("https://"):
        parser.error("需要配对的 HTTPS 接口 ANTHROPIC_BASE_URL 和 ANTHROPIC_API_KEY")
    if args.worker:
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(sys.stderr):
            row = run_task(args.model, args.case[0], args.seed, Path(tmp).resolve())
            print(json.dumps(row), file=sys.__stdout__, flush=True)
        return 0
    if args.repeat < 1:
        parser.error("--repeat 必须为正整数")
    script = Path(__file__).resolve()
    versions = [("candidate", script.parents[2])]
    if args.baseline:
        versions.insert(0, ("baseline", args.baseline.resolve(strict=True)))
    passed = True
    for seed in range(args.seed, args.seed + args.repeat):
        for index, case in enumerate(args.case or DEFAULT_CASES):
            cmd = [
                sys.executable,
                "-c",
                "import runpy,sys; runpy.run_path(sys.argv.pop(1), run_name='__main__')",
                str(script),
                "--live",
                "--worker",
                "--model",
                args.model,
                "--seed",
                str(seed),
                "--case",
                case,
            ]
            for version, repo in versions if (index + seed - args.seed) % 2 == 0 else versions[::-1]:
                try:
                    proc = subprocess.run(
                        cmd,
                        cwd=repo,
                        capture_output=True,
                        timeout=180,
                        text=True,
                        check=True,
                        env={**os.environ, "PYTHONPATH": str(repo)},
                    )
                    row = json.loads(proc.stdout)
                except (subprocess.SubprocessError, ValueError) as exc:
                    row = dict(model=args.model, seed=seed, case=case, passed=False, terminal=type(exc).__name__)
                print(json.dumps(dict(row, version=version)), flush=True)
                passed &= row["passed"] and row.get("metered", False)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
