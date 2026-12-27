"""同一组隔离难题，DeepSeek V4.1 Flash，三套实际执行循环。"""

import argparse
import hashlib
import json
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path

from tools.eol_guard import write_text_keep_eol as write

from . import cross_clients
from .challenge_suite import make
from .cross_meter import URL, meter
from .cross_clients import MODEL

ORDERS = {
    "billing": ("fox", "hana", "codex"),
    "mail": ("hana", "codex", "fox"),
    "release": ("codex", "fox", "hana"),
    "incident": ("fox", "codex", "hana"),
    "regression": ("hana", "fox", "codex"),
}
TIMEOUT = 300


def prepare(case, seed):
    task = make(case, seed)
    files = task.files.copy()
    if case == "incident":
        files["answer.md"] = files["answer.md"].split("可选计算器")[0].strip()
    if case == "regression":
        files["budget.md"] = files["budget.md"].split("可选 scratch.js")[0].strip()
    spec = {
        "sql": "仅一条只读 SQLite 查询，支持窗口函数。",
        "js": "QuickJS 纯函数 function solve(input)，同步返回 JSON 兼容值，不使用宿主 API 或模块语法。每个数据集执行上限 1.5 秒、96 MiB。",
        "json": "只写一个标准 JSON 对象，按题面字段名交付。",
    }[task.language]
    prompt = (
        task.work.split("可用 answer.md")[0]
        + "\n本目录题面文件为"
        + "、".join(files)
        + "。请阅读并按完整契约实现。"
        + f"将完整交付物保存到当前目录 {task.artifact}，不要加 Markdown 围栏。"
        + spec
        + "独立使用当前会话完成，不联网，不创建子代理或其他会话，不访问项目之外的文件，不修改输入。"
        "允许在当前目录用本地命令、python3、node 等自行计算和验证，临时脚本可放在本目录。"
        "没有隐藏测试反馈。完成后简短说明交付及核查情况。"
    )
    digest = hashlib.sha256(json.dumps([prompt, files], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    return task, prompt, files, digest


def score(task, source) -> dict:
    checks = task.grade(source)
    valid = bool(source.strip()) and (task.validate(source) if task.validate else True)
    return dict(valid=valid, score=sum(checks.values()), failed=[k for k, v in checks.items() if not v])


def summarize(records):
    def total(k):
        if records and all(type(r.get(k)) is int for r in records):
            return sum(r[k] for r in records)
        return None

    measured = bool(records) and all(
        r.get("http") == 200
        and r.get("model") == MODEL
        and not r.get("error")
        and r.get("input")
        and r.get("output")
        and r.get("total") == r["input"] + r["output"]
        for r in records
    )
    return dict(
        metered=measured,
        requests=len(records),
        tokens=total("total") if measured else None,
        input=total("input"),
        output=total("output"),
        cached=total("cached"),
        reasoning=total("reasoning"),
    )


def interrupted(row):
    """仅传输中断允许独立复测，超时和判分失败不重测。"""
    errors = {"RemoteProtocolError", "ReadTimeout", "ConnectTimeout", "ReadError", "BrokenPipeError", "WriteError"}
    return (
        not row["metered"]
        and row["status"] != "timeout"
        and any(r.get("error") in errors or r.get("http") in (502, 503, 504) for r in row["records"])
    )


def run(case, seed, client) -> dict:
    task, prompt, files, digest = prepare(case, seed)
    records = []
    with tempfile.TemporaryDirectory(dir="/private/tmp") as tmp:
        base = Path(tmp)
        work = base / "work/hanako"
        work.mkdir(parents=True)
        for k, v in files.items():
            write(work / k, v)
        with meter(records) as (url, gate):
            stamp = datetime.now().astimezone().isoformat(timespec="seconds")
            start = time.monotonic()
            result: dict
            try:
                result = getattr(cross_clients, client)(base, work, url, gate, prompt, TIMEOUT)
            except TimeoutError, subprocess.TimeoutExpired:
                result = dict(done=False, status="timeout", end=time.monotonic(), tools=[])
        end = float(result.pop("end"))
        turn = result.pop("start", None)
        for r in records:
            for k in ("start", "end"):
                if k in r:
                    r[k] = round(r[k] - start, 5)
        path = work / task.artifact
        source = path.read_text() if path.is_file() and not path.is_symlink() and path.stat().st_size <= 48000 else ""
        intact = all(
            (work / k).is_file() and not (work / k).is_symlink() and (work / k).read_bytes() == v.encode()
            for k, v in files.items()
        )
        grade = score(task, source)
        usage = summarize(records)
        done = result["done"] and bool(records) and records[-1].get("finish") == "stop"
        passed = bool(done and grade["valid"] and grade["score"] == 32 and intact)
        return dict(
            case=case,
            seed=seed,
            client=client,
            model=MODEL,
            endpoint=URL,
            started=stamp,
            digest=digest,
            elapsed_s=round(end - start, 4),
            turn_s=round(end - float(turn), 4) if turn else None,
            intact=intact,
            passed=passed,
            **result,
            **usage,
            **grade,
            records=records,
            source=source,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--seed", type=int, default=17)
    parser.add_argument("--transport-retries", type=int, choices=(0, 1, 2), default=0)
    parser.add_argument("--case", nargs="+", choices=ORDERS, default=list(ORDERS))
    parser.add_argument("--client", choices=("fox", "hana", "codex"))
    args = parser.parse_args()
    args.out.mkdir(exist_ok=True, parents=True)
    for case in args.case:
        for name in [args.client] if args.client else ORDERS[case]:
            path = args.out / f"{case}-{name}.json"
            if path.exists():
                raise FileExistsError(path)
            for n in range(1, args.transport_retries + 2):
                print("START", case, name, n, flush=True)
                row = run(case, args.seed, name)
                print("DONE", case, name, row["status"], row["score"], row["elapsed_s"], row["tokens"], flush=True)
                if n <= args.transport_retries and interrupted(row):
                    archive = args.out / "excluded" / f"{case}-{name}-{n}.json"
                    archive.parent.mkdir(exist_ok=True)
                    if archive.exists():
                        raise FileExistsError(archive)
                    write(archive, json.dumps(dict(row, excluded_reason="transport"), ensure_ascii=False) + "\n")
                    continue
                write(path, json.dumps(row, ensure_ascii=False, indent=2) + "\n")
                cut_off = bool(row["records"]) and row["records"][-1].get("finish") == "length"
                rejected = any(r.get("http") in (401, 402, 403, 429) for r in row["records"])
                if rejected or (row["status"] == "child_error" and not cut_off):
                    raise SystemExit("客户端或渠道异常，请核实回执")
                break


if __name__ == "__main__":
    main()
