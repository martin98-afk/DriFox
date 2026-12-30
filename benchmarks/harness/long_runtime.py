"""六端长推理对照，每次交付独立判分，不向被测端泄露隐藏用例。"""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path

from tools.eol_guard import write_text_keep_eol as write

from . import cross_clients
from .cross_meter import MESSAGES_URL, URL, meter
from .cross_runtime import MODEL, ORDERS, interrupted, prepare, score, summarize

AGENTS = ("fox", "hana", "codex", "pi", "dsh", "claude")
OUTPUT = 262144
SECONDS = 3600
MAX_REQUESTS = 80
MAX_TURNS = 3
CONTINUE = (
    "\n请继续上一轮工作。此前保留的文件都在本项目中，请检查未完成的部分、遗漏和边界情况，"
    "自行运行必要的验证，并将完整的修订结果写回原交付文件。请优先落盘，再逐步验证和完善。"
)


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def call_agent(name, root, work, url, gate, prompt, timeout=SECONDS) -> dict:
    if name in ("fox", "hana", "codex"):
        fn = getattr(cross_clients, name)
    else:
        from . import long_clients

        fn = getattr(long_clients, name)
    return fn(root, work, url, gate, prompt, timeout)


def deliver(root, work, name, prompt) -> dict:
    records = []
    with meter(records, limit=MAX_REQUESTS, max_output=OUTPUT, messages_api=name == "claude") as (url, gate):
        stamp = now()
        start = time.monotonic()
        result: dict
        try:
            result = call_agent(name, root, work, url, gate, prompt)
        except TimeoutError, subprocess.TimeoutExpired:
            result = dict(done=False, status="timeout", end=time.monotonic(), tools=[])
        except Exception as exc:
            result = dict(done=False, status="adapter_" + type(exc).__name__, end=time.monotonic(), tools=[])
    records = [dict(r, calls=list(r["calls"])) for r in records]
    elapsed = result.pop("end") - start
    result.pop("start", None)
    for r in records:
        for k in ("start", "end"):
            if k in r:
                r[k] = round(r[k] - start, 5)
    return dict(started=stamp, elapsed_s=round(elapsed, 4), records=records, **result, **summarize(records))


def checkpoint(path, data):
    tmp = path.with_suffix(".tmp")
    write(tmp, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    tmp.replace(path)


def run(case, name, out, seed=17) -> dict:
    task, question, files, digest = prepare(case, seed)
    out.mkdir(exist_ok=True, parents=True)
    path = out / f"{case}-{name}.json"
    if path.exists():
        raise FileExistsError(path)
    rows = []
    test = dict(
        case=case,
        client=name,
        seed=seed,
        model=MODEL,
        endpoint=MESSAGES_URL if name == "claude" else URL,
        digest=digest,
        rounds=rows,
        closed=False,
    )
    base = "/private/tmp" if Path("/private/tmp").is_dir() else None
    with tempfile.TemporaryDirectory(dir=base) as tmp:
        prev = None
        turn = 1
        retries = 0
        while turn <= MAX_TURNS:
            root = Path(tmp) / str(len(rows) + 1)
            work = root / "work/hanako"
            if prev is None:
                work.mkdir(parents=True)
                for k, v in files.items():
                    write(work / k, v)
            else:
                shutil.copytree(prev, work, symlinks=True)
            prompt = question + (CONTINUE if turn > 1 else "")
            print("START", now(), case, name, turn, retries, flush=True)
            row = deliver(root, work, name, prompt)
            artifact = work / task.artifact
            source = ""
            if artifact.is_file() and not artifact.is_symlink() and artifact.stat().st_size <= 48000:
                source = artifact.read_bytes().decode("utf-8", errors="replace")
            intact = all(
                (work / k).is_file() and not (work / k).is_symlink() and (work / k).read_bytes() == v.encode()
                for k, v in files.items()
            )
            grade = score(task, source)
            complete = bool(row["done"] and row["records"] and row["records"][-1].get("finish") == "stop")
            solved = intact and grade["valid"] and grade["score"] == 32
            retry = interrupted(row) and not complete and retries < 2
            row.update(
                turn=turn,
                retry=retries,
                network_retry=retry,
                prompt_hash=hashlib.sha256(prompt.encode()).hexdigest(),
                intact=intact,
                source=source,
                **grade,
                complete=complete,
                passed=bool(complete and solved),
            )
            rows.append(row)
            checkpoint(path, test)
            print(
                "GRADE",
                now(),
                case,
                name,
                turn,
                row["status"],
                row["score"],
                row["requests"],
                row["elapsed_s"],
                row["tokens"],
                flush=True,
            )
            if not row["records"] or any(q.get("http") in (401, 402, 403, 429) for q in row["records"]):
                raise RuntimeError("未接入模型或渠道异常")
            if retry:
                retries += 1
                continue
            if row["passed"] or not intact:
                break
            prev = work
            retries = 0
            turn += 1
    test["closed"] = True
    checkpoint(path, test)
    return test


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--case", choices=ORDERS, required=True)
    parser.add_argument("--client", choices=AGENTS, required=True)
    parser.add_argument("--seed", type=int, default=17)
    args = parser.parse_args()
    if not os.environ.get("OPENCODE_API_KEY"):
        raise SystemExit("需要 OpenCode Go 凭据")
    run(args.case, args.client, args.out, args.seed)


if __name__ == "__main__":
    main()
