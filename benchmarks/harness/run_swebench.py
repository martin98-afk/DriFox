#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""SWE-bench Verified 推理驱动：准备仓库 → 跑 harness → 产出官方格式 predictions。

判分不在本脚本内（需 Linux 容器，走 swebench 官方 harness）。

用法::

    uv run python benchmarks/harness/run_swebench.py --instances psf__requests-6028 --harness drifox
    uv run python benchmarks/harness/run_swebench.py --limit 5 --harness drifox
    uv run python benchmarks/harness/run_swebench.py --instances ... --harness codex
"""

from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import sys
import tarfile
import time
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "tmp" / "swebench" / "verified.jsonl"
WORK = ROOT / "tmp" / "swebench" / "work"
RUNS = ROOT / "tmp" / "harness_runs"

CODEX_EXE = Path(r"C:\Program Files\WindowsApps\OpenAI.Codex_26.1209.2770.0_x64__2p2nqsd0c76g0\app\resources\codex.exe")


def load_instances() -> list[dict]:
    return [json.loads(line) for line in DATA.read_text(encoding="utf-8").splitlines() if line.strip()]


def repo_dir(inst: dict) -> Path:
    return WORK / f"{inst['instance_id']}_{inst['base_commit'][:10]}"


def ensure_repo(inst: dict) -> Path:
    """按 base_commit 取源码树；已有内容则复用。"""
    dst = repo_dir(inst)
    if (dst / ".git").exists():
        return dst
    WORK.mkdir(parents=True, exist_ok=True)
    tmpdir = WORK / f".tmp_{inst['instance_id']}"
    if tmpdir.exists():
        for p in sorted(tmpdir.rglob("*"), reverse=True):
            p.chmod(0o700) if p.is_dir() else None
    url = f"https://codeload.github.com/{inst['repo']}/tar.gz/{inst['base_commit']}"
    print(f"[repo] {url}", flush=True)
    cache = WORK.parent / "cache" / f"{inst['instance_id']}.tar.gz"
    cache.parent.mkdir(parents=True, exist_ok=True)
    if cache.exists():
        blob = cache.read_bytes()
    else:
        import requests as _rq
        blob = _rq.get(url, timeout=600, stream=False).content
        cache.write_bytes(blob)
    with tarfile.open(fileobj=io.BytesIO(blob)) as tar:
        members = tar.getmembers()
        root_name = members[0].name.split("/")[0]
        tar.extractall(WORK, members=members)
    src = WORK / root_name
    if dst.exists():
        import shutil
        shutil.rmtree(dst)
    src.rename(dst)
    for cmd in (["git", "init", "-q"], ["git", "add", "-A"]):
        subprocess.run(cmd, cwd=dst, check=True, capture_output=True)
    subprocess.run(["git", "-c", "user.email=bench@local", "-c", "user.name=bench", "commit", "-qm", "base"],
                   cwd=dst, check=True, capture_output=True)
    return dst


PROMPT = (
    "你正在一个代码仓库里修复一个真实 issue。仓库已经检出到 issue 对应的提交。\n"
    "请阅读代码、定位根因、修改源码让 issue 描述的行为正确，不要修改测试文件。\n"
    "修好后不要提交 commit，保持工作区改动即可。\n\n"
    "===== ISSUE =====\n{problem}\n"
)


PROMPT_STRICT = PROMPT + (
    "\n===== 硬性要求 =====\n"
    "1. 必须实际修改源码文件（用编辑/写入工具落地），只给分析或方案视为未完成。\n"
    "2. 不要写交接文档，不要输出 <ask> 或任何追问。\n"
    "3. 改完用 git diff 确认工作区有非空改动再收尾。\n"
)


def run_drifox(workdir: Path, prompt: str, args, timeout: int) -> dict:
    cmd = [sys.executable, "cli.py", "chat", "-w", str(workdir), "-z", "-", "--json"]
    if args.provider:
        cmd += ["-p", args.provider]
    if args.model:
        cmd += ["-m", args.model]
    return _exec(cmd, ROOT, timeout, stdin_text=prompt)


def run_codex(workdir: Path, prompt: str, args, timeout: int) -> dict:
    env = dict(os.environ)
    env["CODEX_HOME"] = str(ROOT / "tmp" / "codex_home")
    cmd = [str(CODEX_EXE), "exec", "-C", str(workdir), "--skip-git-repo-check",
           "-s", "danger-full-access", prompt]
    return _exec(cmd, workdir, timeout, env=env)


def run_aider(workdir: Path, prompt: str, args, timeout: int) -> dict:
    aider = ROOT / "tmp" / "bench_env" / "Scripts" / "aider.exe"
    cmd = [str(aider), "--model", f"openai/{args.model or 'deepseek-v4.1-flash'}",
           "--openai-api-base", args.base_url, "--openai-api-key", "local-proxy",
           "--message", prompt, "--yes", "--no-stream", "--no-check-update",
           "--no-show-model-warnings", "--no-gitignore", "--map-tokens", "0"]
    return _exec(cmd, workdir, timeout)


def run_dsh(workdir: Path, prompt: str, args, timeout: int) -> dict:
    env = dict(os.environ)
    env["DSH_HOME"] = str(Path(os.environ["TEMP"]) / "dsh_eval")
    env["OC_PROXY_KEY"] = "local-proxy"
    dsh = Path(os.environ["APPDATA"]) / "npm" / "dsh.cmd"
    cmd = [str(dsh), "headless", "--patch", str(ROOT / "tmp" / "dsh_patch_oc.yaml"), "--json", prompt]
    return _exec(cmd, workdir, timeout, env=env)


def _exec(cmd: list[str], cwd: Path, timeout: int, stdin_text: str | None = None,
          env: dict | None = None) -> dict:
    t0 = time.time()
    try:
        proc = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, input=stdin_text,
                              encoding="utf-8", errors="replace", timeout=timeout, env=env)
        out, err, code = proc.stdout, proc.stderr, proc.returncode
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout or ""
        if isinstance(out, bytes):
            out = out.decode("utf-8", "replace")
        err, code = "TIMEOUT", -9
    return {"elapsed_s": round(time.time() - t0, 1), "exit_code": code,
            "output_tail": (out or "")[-800:], "stderr_tail": (err or "")[-400:]}


HARNESSES = {"drifox": run_drifox, "codex": run_codex, "aider": run_aider, "dsh": run_dsh}


def make_patch(workdir: Path) -> str:
    subprocess.run(["git", "add", "-A"], cwd=workdir, capture_output=True)
    diff = subprocess.run(["git", "diff", "--cached"], cwd=workdir, capture_output=True,
                          text=True, encoding="utf-8", errors="replace").stdout
    return diff or ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--harness", required=True, choices=sorted(HARNESSES))
    ap.add_argument("--instances", default="")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--provider", default=None)
    ap.add_argument("--model", default=None)
    ap.add_argument("--base-url", default="http://127.0.0.1:8799/v1")
    ap.add_argument("--timeout", type=int, default=1800)
    ap.add_argument("--tag", default="")
    ap.add_argument("--strict", action="store_true", help="加硬约束：必须落地修改")
    args = ap.parse_args()

    instances = load_instances()
    if args.instances:
        want = {s.strip() for s in args.instances.split(",") if s.strip()}
        instances = [i for i in instances if i["instance_id"] in want]
    if args.limit:
        instances = instances[: args.limit]

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    tag = f"_{args.tag}" if args.tag else ""
    run_dir = RUNS / f"swebench_{args.harness}_{stamp}{tag}"
    run_dir.mkdir(parents=True, exist_ok=True)
    preds_path = run_dir / "predictions.jsonl"
    log_path = run_dir / "results.jsonl"

    meta = {"suite": "swe-bench-verified", "harness": args.harness, "model": args.model,
            "instances": [i["instance_id"] for i in instances], "run": run_dir.name}
    (run_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(meta, ensure_ascii=False), flush=True)

    runner = HARNESSES[args.harness]
    with log_path.open("a", encoding="utf-8") as lf, preds_path.open("a", encoding="utf-8") as pf:
        for idx, inst in enumerate(instances, 1):
            iid = inst["instance_id"]
            workdir = ensure_repo(inst)
            tmpl = PROMPT_STRICT if args.strict else PROMPT
            prompt = tmpl.format(problem=inst["problem_statement"])
            res = runner(workdir, prompt, args, args.timeout)
            patch = make_patch(workdir)
            touched_tests = any("test" in line and line.startswith(("diff --git a/tests", "+++ b/tests"))
                                for line in patch.splitlines())
            row = {"instance_id": iid, "repo": inst["repo"], **res,
                   "patch_chars": len(patch), "touches_tests": touched_tests,
                   "ts": datetime.now().isoformat(timespec="seconds")}
            lf.write(json.dumps(row, ensure_ascii=False) + "\n")
            lf.flush()
            pf.write(json.dumps({"instance_id": iid, "model_name_or_path": args.harness,
                                 "model_patch": patch}, ensure_ascii=False) + "\n")
            pf.flush()
            print(f"[{idx}/{len(instances)}] {iid} {res['elapsed_s']}s patch={len(patch)}B "
                  f"tests_touched={touched_tests} exit={res['exit_code']}", flush=True)

    print(json.dumps({"run_dir": str(run_dir), "predictions": str(preds_path)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
