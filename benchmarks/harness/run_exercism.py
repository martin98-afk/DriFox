#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Exercism 题库 harness 评测驱动。

用 DriFox 无头 CLI 跑 Exercism practice 题，独立判分（pytest），逐题落 JSONL。

用法::

    uv run python benchmarks/harness/run_exercism.py --limit 10
    uv run python benchmarks/harness/run_exercism.py --tasks accumulate,acronym --tag smoke
    uv run python benchmarks/harness/run_exercism.py --limit 40 --resume

设计约束：
- 题目源目录只读，每题复制到独立工作目录，跑完保留现场供复核。
- 测试文件跑前跑后比 sha256，被改动即判 invalid（模型偷改测试不算通过）。
- 判分不读模型自述，只认 pytest 退出码。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EXERCISM = ROOT / "tmp" / "exercism-python" / "exercises" / "practice"
RUNS = ROOT / "tmp" / "harness_runs"

PROMPT = (
    "这是 Exercism 练习 {slug}。当前目录里 {slug}.py 是待实现的存根，{slug}_test.py 是测试"
    "（禁止修改），.docs/instructions.md 是题目要求。"
    "请实现 {slug}.py 让全部测试通过，不要改动测试文件。"
    "完成后必须用终端真实执行 pytest 并确认结果。"
)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_file(d: Path) -> Path | None:
    """题目的测试文件（命名不总是 <slug>_test.py，如 armstrong_numbers_test.py）。"""
    hits = sorted(p for p in d.glob("*_test.py") if p.is_file())
    return hits[0] if hits else None


def discover(min_tests: int = 3) -> list[str]:
    """列出可用题目：有测试文件、无额外依赖、测试数达阈值。"""
    out = []
    for d in sorted(EXERCISM.iterdir()):
        if not d.is_dir():
            continue
        test = test_file(d)
        stub = d / f"{d.name}.py"
        if test is None or not stub.exists():
            continue
        if (d / "requirements.txt").exists():
            continue  # 需要第三方依赖，跳过
        n = len(re.findall(r"\bdef test_", test.read_text(encoding="utf-8", errors="ignore")))
        if n < min_tests:
            continue
        out.append(d.name)
    return out


def prepare(slug: str, run_dir: Path) -> Path:
    dst = run_dir / slug
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(EXERCISM / slug, dst)
    return dst


def run_agent(slug: str, workdir: Path, timeout: int, provider: str | None, model: str | None) -> dict:
    cmd = [
        sys.executable, "cli.py", "chat",
        "-w", str(workdir),
        "-z", PROMPT.format(slug=slug),
        "--json",
    ]
    if provider:
        cmd += ["-p", provider]
    if model:
        cmd += ["-m", model]

    t0 = time.time()
    try:
        proc = subprocess.run(
            cmd, cwd=str(ROOT), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
        )
        out, err, code = proc.stdout, proc.stderr, proc.returncode
    except subprocess.TimeoutExpired as exc:
        out = (exc.stdout or b"").decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        err = "TIMEOUT"
        code = -9
    elapsed = round(time.time() - t0, 1)

    payload = {}
    m = re.search(r"\{[\s\S]*\}\s*$", out or "")
    if m:
        try:
            payload = json.loads(m.group(0))
        except json.JSONDecodeError:
            payload = {}
    tools = payload.get("tool_calls") or []
    return {
        "elapsed_s": elapsed,
        "exit_code": code,
        "session_id": payload.get("session_id"),
        "tool_calls": len(tools),
        "tool_names": [t.get("name") for t in tools],
        "agent_error": payload.get("error"),
        "stderr_tail": (err or "")[-400:],
    }


def judge(workdir: Path, test_path: Path, test_sha_before: str) -> dict:
    tests_touched = (not test_path.exists()) or sha256(test_path) != test_sha_before
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", test_path.name, "-q", "--no-header", "-p", "no:cacheprovider"],
        cwd=str(workdir), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
    )
    tail = (proc.stdout or "").strip().splitlines()
    return {
        "passed": proc.returncode == 0 and not tests_touched,
        "pytest_code": proc.returncode,
        "tests_touched": tests_touched,
        "pytest_tail": tail[-1] if tail else "",
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--offset", type=int, default=0)
    ap.add_argument("--tasks", default="")
    ap.add_argument("--provider", default=None)
    ap.add_argument("--model", default=None)
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--tag", default="")
    ap.add_argument("--min-tests", type=int, default=3)
    ap.add_argument("--resume", action="store_true", help="已有结果的题跳过")
    ap.add_argument("--run-dir", default="", help="复跑指定 run 目录（配合 --resume）")
    args = ap.parse_args()

    all_tasks = discover(args.min_tests)
    if args.tasks:
        selected = [t.strip() for t in args.tasks.split(",") if t.strip()]
    else:
        selected = all_tasks[args.offset: args.offset + args.limit]

    if args.run_dir:
        run_dir = Path(args.run_dir)
    else:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        tag = f"_{args.tag}" if args.tag else ""
        run_dir = RUNS / f"drifox_exercism_{stamp}{tag}"
    run_dir.mkdir(parents=True, exist_ok=True)
    log_path = run_dir / "results.jsonl"
    done = set()
    if args.resume and log_path.exists():
        for line in log_path.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
                if r.get("passed"):
                    done.add(r["slug"])
            except json.JSONDecodeError:
                pass

    meta = {
        "suite": "exercism-python",
        "harness": "drifox-cli",
        "provider": args.provider,
        "model": args.model,
        "tasks_total": len(selected),
        "discovered_total": len(all_tasks),
        "started": run_dir.name,
    }
    (run_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(meta, ensure_ascii=False))

    with log_path.open("a", encoding="utf-8") as fp:
        for i, slug in enumerate(selected, 1):
            if slug in done:
                print(f"[{i}/{len(selected)}] {slug} SKIP", flush=True)
                continue
            workdir = prepare(slug, run_dir)
            tf = test_file(workdir)
            before = sha256(tf)
            agent = run_agent(slug, workdir, args.timeout, args.provider, args.model)
            verdict = judge(workdir, tf, before)
            row = {"slug": slug, **agent, **verdict, "ts": datetime.now().isoformat(timespec="seconds")}
            fp.write(json.dumps(row, ensure_ascii=False) + "\n")
            fp.flush()
            print(f"[{i}/{len(selected)}] {slug} {'PASS' if verdict['passed'] else 'FAIL'} "
                  f"{agent['elapsed_s']}s tools={agent['tool_calls']} {verdict['pytest_tail'][:60]}", flush=True)

    rows = [json.loads(x) for x in log_path.read_text(encoding="utf-8").splitlines() if x.strip()]
    ok = sum(1 for r in rows if r.get("passed"))
    summary = {
        "run_dir": str(run_dir),
        "passed": ok,
        "total": len(rows),
        "score": round(ok / len(rows), 4) if rows else 0.0,
        "avg_elapsed_s": round(sum(r["elapsed_s"] for r in rows) / len(rows), 1) if rows else 0,
        "avg_tools": round(sum(r["tool_calls"] for r in rows) / len(rows), 1) if rows else 0,
        "invalid": sum(1 for r in rows if r.get("tests_touched")),
    }
    (run_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
