#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""多 harness 同题对照驱动（Exercism 题库）。

同一题单、同一 prompt、同一判分器，只换 harness：
- drifox：`cli.py chat -z --json`
- aider：aider-chat 非交互 `--message`，经本地代理注入网关必需请求头
- codex：codex exec（独立 CODEX_HOME，responses 协议走同一代理）
- dsh：DeepSeek Harness headless（profile patch 切到同一代理与模型）

判分只认 pytest 退出码；测试文件被改动记 invalid。

用法::

    uv run python benchmarks/harness/run_harness.py --harness codex --limit 12
    uv run python benchmarks/harness/run_harness.py --harness drifox --tasks acronym,bob
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from run_exercism import ROOT, RUNS, discover, judge, prepare, sha256, test_file  # noqa: E402

PROMPT_ZH = (
    "这是 Exercism 练习 {slug}。当前目录里 {slug}.py 是待实现的存根，{slug}_test.py 是测试"
    "（禁止修改），.docs/instructions.md 是题目要求。"
    "请实现 {slug}.py 让全部测试通过，不要改动测试文件。"
    "完成后必须用终端真实执行 pytest 并确认结果。"
)

CODEX_EXE = Path(r"C:\Program Files\WindowsApps\OpenAI.Codex_26.1209.2770.0_x64__2p2nqsd0c76g0\app\resources\codex.exe")


def run_drifox(workdir: Path, slug: str, args, timeout: int) -> dict:
    cmd = [sys.executable, "cli.py", "chat", "-w", str(workdir), "-z", PROMPT_ZH.format(slug=slug), "--json"]
    if args.provider:
        cmd += ["-p", args.provider]
    if args.model:
        cmd += ["-m", args.model]
    return _exec(cmd, Path(ROOT), timeout)


def run_aider(workdir: Path, slug: str, args, timeout: int) -> dict:
    for cmd in (["git", "init", "-q"], ["git", "add", "-A"]):
        subprocess.run(cmd, cwd=workdir, check=False, capture_output=True)
    subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=bench", "commit", "-qm", "init"],
                   cwd=workdir, capture_output=True)
    aider = ROOT / "tmp" / "bench_env" / "Scripts" / "aider.exe"
    cmd = [
        str(aider),
        "--model", f"openai/{args.model or 'deepseek-v4.1-flash'}",
        "--openai-api-base", args.base_url,
        "--openai-api-key", "local-proxy",
        "--message", PROMPT_ZH.format(slug=slug),
        "--yes", "--no-stream", "--no-check-update", "--no-show-model-warnings",
        "--no-gitignore", "--map-tokens", "0",
        "--test-cmd", f"python -m pytest {slug}_test.py -q",
    ]
    return _exec(cmd, workdir, timeout)


def run_codex(workdir: Path, slug: str, args, timeout: int) -> dict:
    env = dict(os.environ)
    env["CODEX_HOME"] = str(ROOT / "tmp" / "codex_home")
    cmd = [str(CODEX_EXE), "exec", "-C", str(workdir), "--skip-git-repo-check",
           "-s", "danger-full-access", PROMPT_ZH.format(slug=slug)]
    return _exec(cmd, workdir, timeout, env=env)


def run_dsh(workdir: Path, slug: str, args, timeout: int) -> dict:
    env = dict(os.environ)
    env["DSH_HOME"] = str(Path(os.environ["TEMP"]) / "dsh_eval")
    env["OC_PROXY_KEY"] = "local-proxy"
    dsh = Path(os.environ["APPDATA"]) / "npm" / "dsh.cmd"
    cmd = [str(dsh), "headless", "--patch", str(ROOT / "tmp" / "dsh_patch_oc.yaml"),
           "--json", PROMPT_ZH.format(slug=slug)]
    return _exec(cmd, workdir, timeout, env=env)


def _exec(cmd: list[str], cwd: Path, timeout: int, env: dict | None = None) -> dict:
    t0 = time.time()
    try:
        proc = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout, env=env)
        out, err, code = proc.stdout, proc.stderr, proc.returncode
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout or ""
        if isinstance(out, bytes):
            out = out.decode("utf-8", "replace")
        err, code = "TIMEOUT", -9
    elapsed = round(time.time() - t0, 1)
    payload = {}
    m = re.search(r"\{[\s\S]*\}\s*$", out or "")
    if m:
        try:
            payload = json.loads(m.group(0))
        except json.JSONDecodeError:
            payload = {}
    tools = payload.get("tool_calls") or []
    usage = re.findall(r'"totalTokens"\s*:\s*(\d+)', out or "")
    return {
        "elapsed_s": elapsed,
        "exit_code": code,
        "session_id": payload.get("session_id"),
        "tool_calls": len(tools),
        "tokens": int(usage[-1]) if usage else None,
        "agent_error": payload.get("error"),
        "output_tail": (out or "")[-600:],
        "stderr_tail": (err or "")[-300:],
    }


HARNESSES = {"drifox": run_drifox, "aider": run_aider, "codex": run_codex, "dsh": run_dsh}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--harness", required=True, choices=sorted(HARNESSES))
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--offset", type=int, default=0)
    ap.add_argument("--tasks", default="")
    ap.add_argument("--provider", default=None)
    ap.add_argument("--model", default=None)
    ap.add_argument("--base-url", default="http://127.0.0.1:8799/v1")
    ap.add_argument("--timeout", type=int, default=900)
    ap.add_argument("--tag", default="")
    ap.add_argument("--min-tests", type=int, default=3)
    ap.add_argument("--run-dir", default="")
    args = ap.parse_args()

    all_tasks = discover(args.min_tests)
    selected = ([t.strip() for t in args.tasks.split(",") if t.strip()]
                if args.tasks else all_tasks[args.offset:args.offset + args.limit])

    if args.run_dir:
        run_dir = Path(args.run_dir)
    else:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        tag = f"_{args.tag}" if args.tag else ""
        run_dir = RUNS / f"{args.harness}_exercism_{stamp}{tag}"
    run_dir.mkdir(parents=True, exist_ok=True)
    log_path = run_dir / "results.jsonl"

    meta = {
        "suite": "exercism-python", "harness": args.harness, "provider": args.provider,
        "model": args.model, "tasks_total": len(selected), "discovered_total": len(all_tasks),
        "run": run_dir.name,
    }
    (run_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(meta, ensure_ascii=False), flush=True)

    runner = HARNESSES[args.harness]
    with log_path.open("a", encoding="utf-8") as fp:
        for i, slug in enumerate(selected, 1):
            workdir = prepare(slug, run_dir)
            tf = test_file(workdir)
            before = sha256(tf)
            agent = runner(workdir, slug, args, args.timeout)
            verdict = judge(workdir, tf, before)
            row = {"slug": slug, "harness": args.harness, **agent, **verdict,
                   "ts": datetime.now().isoformat(timespec="seconds")}
            fp.write(json.dumps(row, ensure_ascii=False) + "\n")
            fp.flush()
            print(f"[{i}/{len(selected)}] {slug} {'PASS' if verdict['passed'] else 'FAIL'} "
                  f"{agent['elapsed_s']}s {verdict['pytest_tail'][:50]}", flush=True)

    rows = [json.loads(x) for x in log_path.read_text(encoding="utf-8").splitlines() if x.strip()]
    ok = sum(1 for r in rows if r.get("passed"))
    summary = {
        "run": run_dir.name, "harness": args.harness, "passed": ok, "total": len(rows),
        "score": round(ok / len(rows), 4) if rows else 0.0,
        "avg_elapsed_s": round(sum(r["elapsed_s"] for r in rows) / len(rows), 1) if rows else 0,
        "invalid": sum(1 for r in rows if r.get("tests_touched")),
        "failed_slugs": [r["slug"] for r in rows if not r.get("passed")],
    }
    (run_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
