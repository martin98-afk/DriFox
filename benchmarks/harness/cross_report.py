"""离线复核三方原始回执，按同题全对条件配对，另验未公开的压力数据。"""

import argparse
import json
from pathlib import Path

from .challenge_stress import grade_stress
from .cross_runtime import MODEL, ORDERS, URL, interrupted, prepare, score, summarize

CLIENTS = ("fox", "hana", "codex")


def require(ok, label):
    if not ok:
        raise ValueError(label)


def verify(row):
    name = row["client"]
    case = row["case"]
    task, _, _, digest = prepare(case, row["seed"])
    label = f"{case}/{name}"
    require(name in CLIENTS and row["model"] == MODEL and row["digest"] == digest, label + " 题面或模型不符")
    require(row["endpoint"] == URL, label + " 渠道不符")
    require(
        all(r.get("model", MODEL) == MODEL and r.get("upstream_limit", 32768) == 32768 for r in row["records"]),
        label + " 上游模型或输出上限",
    )
    metering = summarize(row["records"])
    for k, v in {**score(task, row["source"]), **metering}.items():
        require(row[k] == v, label + " " + k)
    require(row["elapsed_s"] > 0, label + " 无有效耗时")
    if row["records"]:
        require(
            all(
                0 <= r["start"] < row["elapsed_s"]
                and (r["start"] <= r["end"] if "end" in r else not row["metered"] and not row["done"])
                for r in row["records"]
            ),
            label + " 请求时序",
        )
    done = row["done"] and bool(row["records"]) and row["records"][-1].get("finish") == "stop"
    passed = bool(done and row["valid"] and row["intact"] and row["score"] == 32)
    require(row["passed"] == passed, label + " 任务终态")
    if name == "codex" and row.get("cli_usage") and row["metered"]:
        require(
            row["cli_usage"]["input_tokens"] == row["input"] and row["cli_usage"]["output_tokens"] == row["output"],
            label + " 双端计量",
        )
    if task.language != "json":
        return sum(grade_stress(case, row["source"]).values())
    return None


def known_usage(rows):
    """仅累计已拿到且通过校验的逐请求回执，另报缺失数。"""
    records = [r for row in rows for r in row["records"]]
    known = [r for r in records if summarize([r])["metered"]]
    return {
        "known_tokens": sum(r["total"] for r in known),
        "missing_receipts": len(records) - len(known),
    }


def matrix(rows):
    by_key = {(r["case"], r["client"]): r for r in rows}
    keys = {(task, name) for task in ORDERS for name in CLIENTS}
    require(len(rows) == len(by_key) and set(by_key) == keys, "有重复或缺失的测量")
    require(len({r["seed"] for r in rows}) == 1, "种子不一致")
    for case in ORDERS:
        require(len({by_key[case, k]["digest"] for k in CLIENTS}) == 1, "题面不一致")
    return by_key


def summary(rows) -> dict:
    by_key = matrix(rows)
    common = [case for case in ORDERS if all(by_key[case, k]["passed"] for k in CLIENTS)]

    def describe(names):
        out = {}
        for client in CLIENTS:
            batch = [by_key[k, client] for k in names]
            stats = {
                k: sum(r[k] for r in batch) if all(r[k] is not None for r in batch) else None
                for k in ("requests", "passed", "score", "input", "output", "tokens", "reasoning", "cached")
            }
            stats["seconds"] = round(sum(r["elapsed_s"] for r in batch), 4)
            stats.update(known_usage(batch))
            out[client] = stats
        return out

    return dict(attempts=describe(ORDERS), common=common, all_passed=describe(common) if common else None)


def history(rows, excluded) -> dict:
    """分别保留首轮和包含网络重跑的实际消耗，作废的环境诊断不计入。"""
    last = matrix(rows)
    first = last.copy()
    all_runs = list(rows)
    for row in excluded:
        key = (row["case"], row["client"])
        require(row["digest"] == last[key]["digest"], "重测题面不一致")
        require(row["started"] < last[key]["started"], "重测时间错误")
        if row["excluded_reason"] == "nested_sandbox":
            require(key == ("billing", "hana"), "沙箱记录错误")
            continue
        require(row["excluded_reason"] == "transport" and interrupted(row), "非传输异常重试")
        if row["started"] < first[key]["started"]:
            first[key] = row
        all_runs.append(row)
    require(len({(r["case"], r["client"], r["started"]) for r in all_runs}) == len(all_runs), "重复的尝试")
    totals = {}
    for client in CLIENTS:
        batch = [r for r in all_runs if r["client"] == client]
        totals[client] = dict(
            runs=len(batch),
            seconds=round(sum(r["elapsed_s"] for r in batch), 4),
            requests=sum(r["requests"] for r in batch),
            **known_usage(batch),
        )
    return dict(first=summary(list(first.values()))["attempts"], including_retries=totals)


def read_rows(path: Path):
    if path.is_dir():
        return [json.loads(p.read_bytes()) for p in sorted(path.glob("*.json"))]
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("--excluded", type=Path, help="附带已作废的沙箱记录及触发重试的传输异常记录")
    args = parser.parse_args()
    rows = read_rows(args.file)
    result = summary(rows)
    stress = {}
    for row in rows:
        count = verify(row)
        if count is not None:
            stress.setdefault(row["case"], {})[row["client"]] = count
    if args.excluded:
        excluded = read_rows(args.excluded)
        for row in excluded:
            verify(row)
        result.update(history(rows, excluded))
    print(json.dumps({**result, "extra_per_64": stress}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
