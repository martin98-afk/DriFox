"""综合难题联测。相同上游、独立项目、以交付文件验收，首次未全对可再交付一次。"""

import argparse
import hashlib
import itertools
import json
import os
import tempfile
from functools import partial
from pathlib import Path
from unittest.mock import patch

import httpx

from tools.eol_guard import write_text_keep_eol as write

from . import cross_meter, long_runtime
from .cross_report import read_rows, require
from .cross_runtime import MODEL, summarize
from .frontier_tasks import TASKS, Problem, build
from .long_runtime import AGENTS, MAX_REQUESTS, OUTPUT, checkpoint, deliver

PREFIX = (
    "请独立完成当前项目里的任务。只查阅项目内的业务资料，不联网、不委派。可以使用本地工具和脚本。"
    "不得修改原始资料。交付文件直接放在项目根目录，文本使用 UTF-8。文件内容才是最终交付，完成后在聊天中简短确认。\n"
)
REVIEW = "\n这是最后一次交付机会。检查现有成果，重新核对每项要求和边界情况，修订必要的地方后保存完整交付。"
SEED = 73
SUPPLEMENT = ("witness", "stock")


def sha(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def identity(task: Problem) -> str:
    return sha(json.dumps([PREFIX + task.prompt, REVIEW, task.inputs, task.output], sort_keys=True).encode())


def capture(work: Path, task: Problem) -> dict:
    files = {}
    source = ""
    if not work.is_symlink() and not work.parent.is_symlink() and work.is_dir():
        for name in (*task.inputs, task.output):
            p = work / name
            if p.is_symlink() or not p.is_file() or p.stat().st_nlink != 1 or p.stat().st_size > 256000:
                continue
            raw = p.read_bytes()
            files[name] = sha(raw)
            if name == task.output:
                try:
                    source = raw.decode("utf-8")
                except UnicodeDecodeError:
                    pass
    return dict(files=files, source=source)


def grade(task: Problem, row: dict) -> dict:
    main = [q for q in row["records"] if q.get("tools")]
    intact = all(row["files"].get(name) == sha(v.encode()) for name, v in task.inputs.items())
    actual = row["source"]
    exists = bool(actual.strip() and row["files"].get(task.output) == sha(actual.encode()))
    complete = bool(row["done"] and main and main[-1].get("finish") == "stop")
    checks = task.grade(actual)
    require(checks and all(type(v) is bool for v in checks.values()), "判分异常")
    earned = sum(checks.values()) if intact and exists and complete else 0
    return dict(
        complete=complete,
        intact=intact,
        exists=exists,
        checks=checks,
        earned=earned,
        possible=len(checks),
        passed=earned == len(checks),
        main=len(main),
    )


def interrupted(row: dict) -> bool:
    """无交付、无完整回执且存在传输异常，才允许另存同题原始重测。"""
    return (
        not row["complete"]
        and not row["source"]
        and not row["metered"]
        and any(q.get("error") or q.get("http") != 200 or not q.get("end") for q in row["records"])
    )


def run(case: str, name: str, seed: int, out: Path, review: bool = False, *, recover: bool = False):
    task = build(case, seed)
    out.mkdir(exist_ok=True, parents=True)
    path = out / f"{case}-{name}-{seed}.json"
    data: dict = dict(
        case=case,
        client=name,
        seed=seed,
        model=MODEL,
        endpoint=cross_meter.COMMAND_URL,
        digest=identity(task),
        rounds=[],
    )
    require(not (review and recover), "重测与补交互斥")
    if review or recover:
        data = json.loads(path.read_bytes())
        require((data["case"], data["client"], data["seed"]) == (case, name, seed), "续做目标不符")
        verify(data)
        if data["rounds"][-1]["passed"]:
            print("SKIP", case, name, flush=True)
            return
        require(len(data["rounds"]) == 1, "已复核")
        if recover:
            require(interrupted(data["rounds"][0]), "只允许重测没有交付的传输中断")
            data.setdefault("interrupted", []).extend(data["rounds"])
            data["rounds"] = []
    elif path.exists():
        raise FileExistsError(path)
    prompt = PREFIX + task.prompt + (REVIEW if review else "")
    with tempfile.TemporaryDirectory(dir="/private/tmp") as tmp:
        root = Path(tmp)
        work = root / "work/hanako"
        work.mkdir(parents=True)
        for k, v in task.inputs.items():
            write(work / k, v)
        if review and (previous := data["rounds"][0]["source"]):
            write(work / task.output, previous)
        print("BEGIN", case, name, "review" if review else "first", flush=True)
        r = deliver(root, work, name, prompt)
        r.update(prompt_hash=sha(prompt.encode()), **capture(work, task))
        r.update(grade(task, r))
        data["rounds"].append(r)
        checkpoint(path, data)
        print(
            "END",
            case,
            name,
            r["status"],
            r["earned"],
            r["possible"],
            r["requests"],
            r["elapsed_s"],
            r["tokens"],
            flush=True,
        )
        verify(data)
        if not r["records"] or any(q.get("http") in (401, 402, 403, 429) for q in r["records"]):
            raise RuntimeError("未接入模型或渠道异常")


def verify(data: dict):
    name = data["client"]
    case = data["case"]
    task = build(case, data["seed"])
    label = f"{name}/{case}"
    require(
        name in AGENTS and data["model"] == MODEL and data["endpoint"] == cross_meter.COMMAND_URL, label + " 模型或渠道"
    )
    require(identity(task) == data["digest"] and 1 <= len(data["rounds"]) <= 2, label + " 题目或轮次")
    for prior in data.get("interrupted", []):
        require(interrupted(prior), label + " 不得替换正常样本")
        verify(dict(data, interrupted=[], rounds=[prior]))
    for idx, row in enumerate(data["rounds"]):
        prompt = PREFIX + task.prompt + (REVIEW if idx else "")
        require(not idx or not data["rounds"][0]["passed"], label + " 不应补交")
        require(row["prompt_hash"] == sha(prompt.encode()), label + " 提示不符")
        require(row["elapsed_s"] > 0 and len(row["records"]) <= MAX_REQUESTS, label + " 计时或请求数")
        for q in row["records"]:
            require(q.get("protocol") == {"claude": "messages", "codex": "responses"}.get(name), label + " 协议")
            require(
                q.get("upstream_limit") == OUTPUT
                and q.get("model", MODEL) == MODEL
                and q.get("upstream_model", cross_meter.COMMAND_MODEL) == cross_meter.COMMAND_MODEL,
                label + " 上游不符",
            )
            if q.get("finish"):
                require(q.get("upstream_model") == cross_meter.COMMAND_MODEL, label + " 未确认模型")
            require(
                0 <= q["start"] < row["elapsed_s"] and q["start"] <= q.get("end", row["elapsed_s"]), label + " 时序"
            )
        for key, value in {**grade(task, row), **summarize(row["records"])}.items():
            require(row[key] == value, label + " " + key)


def request_seconds(row: dict) -> float | None:
    """每次交付单独合并重叠请求区间，限制在客户端计时范围内。"""
    if any("end" not in q for q in row["records"]):
        return None
    covered = 0.0
    until = 0.0
    for q in sorted(row["records"], key=lambda item: item["start"]):
        end = min(q["end"], row["elapsed_s"])
        covered += max(0, end - max(until, q["start"]))
        until = max(until, end)
    return covered


def aggregate(data: list[dict], first=False, include_interrupted=False) -> dict:
    selected = [r["rounds"][:1] if first else r["rounds"] for r in data]
    if include_interrupted:
        selected = [r.get("interrupted", []) + rounds for r, rounds in zip(data, selected, strict=True)]
    last = [group[0 if first else -1] for group in selected]
    all_rows = last if first else list(itertools.chain.from_iterable(selected))
    records = [q for row in all_rows for q in row["records"]]
    usage = summarize(records)
    durations = [request_seconds(row) for row in all_rows]
    # 只在完整交付后计一次成功。复核和中断的请求也占用各自统计口径下的预算。
    counts = [
        sum(len(r["records"]) for r in (group[:1] if first else group))
        for group, row in zip(selected, last, strict=True)
        if row["passed"]
    ]
    return dict(
        tasks=len(last),
        passed=len(counts),
        passed_within={str(limit): sum(n <= limit for n in counts) for limit in (5, 10, 15, 20, 40, 80)},
        score_pct=round(100 * sum(r["earned"] / r["possible"] for r in last) / len(last), 2),
        deliveries=len(all_rows),
        main=sum(r["main"] for r in all_rows),
        requests=len(records),
        elapsed_s=round(sum(r["elapsed_s"] for r in all_rows), 4),
        request_s=None if None in durations else round(sum(x for x in durations if x is not None), 4),
        tokens=usage["tokens"] if all(row["metered"] for row in all_rows) else None,
        known_tokens=sum(q["total"] for q in records if summarize([q])["metered"]),
        unknown_requests=sum(not summarize([q])["metered"] for q in records),
        input=usage["input"],
        output=usage["output"],
    )


def report(data: list[dict]) -> dict:
    require(data, "无样本")
    matrix = {}
    for d in data:
        verify(d)
        key = (d["case"], d["client"], d["seed"])
        require(key not in matrix, "重复样本")
        matrix[key] = d
    seeds = {d["seed"] for d in data}
    require(matrix.keys() == set(itertools.product(TASKS, AGENTS, seeds)), "缺少同种子样本")
    for d in data:
        require(d["rounds"][-1]["passed"] or len(d["rounds"]) == 2, "缺少复核轮")
    paired = [
        (c, s)
        for c, s in itertools.product(TASKS, seeds)
        if all(matrix[c, a, s]["rounds"][-1]["passed"] for a in AGENTS)
    ]
    paired_first = [(c, s) for c, s in paired if all(matrix[c, a, s]["rounds"][0]["passed"] for a in AGENTS)]
    result: dict = {"paired": paired, "paired_first": paired_first}
    for a in AGENTS:
        own = [d for d in data if d["client"] == a]
        result[a] = dict(
            groups={
                group: {"first": aggregate(batch, True), "final": aggregate(batch)}
                for group, batch in [
                    ("main", [d for d in own if d["case"] not in SUPPLEMENT]),
                    ("supplement", [d for d in own if d["case"] in SUPPLEMENT]),
                ]
                if batch
            },
            first=aggregate(own, True),
            final=aggregate(own),
            original_first=aggregate(own, True, True),
            all_attempts=aggregate(own, False, True),
            common_first=aggregate([matrix[c, a, s] for c, s in paired_first], first=True) if paired_first else None,
            common=aggregate([matrix[c, a, s] for c, s in paired]) if paired else None,
            cases={
                f"{c}/{s}": [
                    [r["earned"], r["possible"], r["main"], r["requests"], r["elapsed_s"], r["tokens"]]
                    for r in matrix[c, a, s]["rounds"]
                ]
                for c, s in itertools.product(TASKS, seeds)
            },
        )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--live", action="store_true")
    mode.add_argument("--check", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--seed", type=int, default=SEED)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--review", action="store_true")
    action.add_argument("--recover", action="store_true")
    parser.add_argument("--client", choices=AGENTS)
    parser.add_argument("--case", choices=list(TASKS), nargs="+", default=list(TASKS))
    args = parser.parse_args()
    if args.check:
        print(json.dumps(report(read_rows(args.check)), ensure_ascii=False, indent=2))
        return
    if not args.out or not args.client or not os.environ.get("COMMAND_CODE_API_KEY"):
        parser.error("实测需要 --client、--out 和 COMMAND_CODE_API_KEY")
    with httpx.Client(
        transport=httpx.HTTPTransport(retries=3, trust_env=False), timeout=240, trust_env=False
    ) as client:
        with patch.object(long_runtime, "meter", partial(cross_meter.meter, command_code=True, client=client)):
            for case in args.case:
                run(case, args.client, args.seed, args.out, args.review, recover=args.recover)


if __name__ == "__main__":
    main()
