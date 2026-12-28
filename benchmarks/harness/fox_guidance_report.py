"""按服务线路重判 Fox 的交付与通用任务。只比较各版都收齐的交付，另列中断和全部消耗。"""

import argparse
import json
from pathlib import Path

from . import fox_assistant as assistant
from .cross_meter import COMMAND_MODEL, COMMAND_URL, URL
from .cross_report import known_usage, read_rows, require
from .cross_runtime import MODEL, ORDERS, score, summarize
from .fox_delivery_report import EXTRA, measures, verify_transfer
from .fox_transfer import prepare_extra
from .long_report import verify_run
from .long_runtime import OUTPUT

ARCHIVE = Path(__file__).with_name("fox-guidance-20261228.jsonl")
ARMS = {"go": ("base", "goal", "batch"), "command": ("base", "wire")}
LONG = (*ORDERS, *EXTRA)


def verify_long(run):
    case = run["case"]
    require(run["client"] == "fox" and run.get("seed", 17) == 17, "客户端或种子有误")
    if case in ORDERS:
        return verify_run(run, endpoint=COMMAND_URL if run["provider"] == "command" else URL, allow_quota_stop=True)
    if run["closed"]:
        return verify_transfer(run)
    # 迁移题单次交付中断也要留下，不能作为普通的完整交付。
    task, _, digest = prepare_extra(case)
    require(run["digest"] == digest and len(run["rounds"]) == 1, case)
    r = run["rounds"][0]
    require(not any(r[k] for k in ("complete", "passed", "metered", "network_retry")), case)
    if r["done"]:
        require(r["records"][-1].get("finish") == "stop" and r["status"] == "completed", case)
        require(not summarize(r["records"])["metered"], "缺失用量的标记不符")
    require(r["turn"] == 1 and r["retry"] == 0 and r["records"], case)
    for q in r["records"]:
        require(q["upstream_limit"] == OUTPUT and q.get("model", MODEL) == MODEL, case)
        require(0 <= q["start"] < r["elapsed_s"] and q["start"] <= q.get("end", r["elapsed_s"]), case)
    for k, v in {**score(task, r["source"]), **summarize(r["records"])}.items():
        require(r[k] == v, k)
    return None


def assistant_totals(rows):
    for r in rows:
        assistant.check(r)
    return dict(
        tasks=len(rows),
        passed=sum(r["passed"] for r in rows),
        requests=sum(r["requests"] for r in rows),
        seconds=round(sum(r["elapsed_s"] for r in rows), 4),
        tokens=sum(r["tokens"] for r in rows),
        failed_edits=sum(name == "edit" and not ok for r in rows for name, ok in r["tools"]),
    )


def verify(r):
    provider, arm, case = r["provider"], r["arm"], r["case"]
    require(provider in ARMS and arm in (*ARMS[provider], "wire") and r["sample"] in (1, 2), "线路或版本不符")
    for row in r.get("rounds", [r]):
        for q in row["records"]:
            if provider == "command" and q.get("model"):
                require(q.get("upstream_model") == COMMAND_MODEL and not q.get("mismatch"), "上游模型不符")
            elif provider == "go":
                require("upstream_model" not in q, "混用服务")
    if r.get("request_only"):
        # 仅有独立的渠道拒绝回执，不能推算完整客户端耗时。
        require(provider == "go" and arm == "wire" and case in ORDERS, "错误的孤立请求")
        require(r["elapsed_s"] is None and not r["metered"] and not r["done"], "异常计量")
        require(len(r["records"]) == r["requests"] == 1, "异常请求数")
        q = r["records"][0]
        require(q.get("http") == 429 and q.get("rejected") and not q.get("finish"), "拒绝回执不符")
        return None
    if case in LONG:
        return verify_long(r)
    if r["metered"]:
        assistant.check(r)
    else:
        require(r["prompt"] == assistant.task(case)[0] and not r["done"] and not r["passed"], "中断状态有误")
        require(r["records"][-1].get("http") == 429 and r["records"][-1].get("rejected"), "缺少拒绝记录")
        for k, v in summarize(r["records"]).items():
            require(r[k] == v, k)
    return None


def pair(data, arms, names, first=False) -> dict:
    """以题目和采样编号配对。答错但有完整回执也必须算，绝不挑选最高得分。"""
    keys = sorted({(name, i) for a, name, i in data if name in names and a in arms})
    groups = {v: [] for v in arms}
    common = []
    for case, i in keys:
        match = [data.get((a, case, i)) for a in arms]
        if not all(r and not r.get("request_only") for r in match):
            continue
        if first:
            match = [dict(r, rounds=[t for t in r["rounds"] if t["turn"] == 1]) for r in match]
        if not all(t["metered"] and t["done"] for r in match for t in r.get("rounds", [r])):
            continue
        common.append(f"{case}/{i}")
        for v, r in zip(arms, match, strict=True):
            groups[v].append(r)
    return dict(
        common=common,
        results={
            v: measures(rs)["final"] if "rounds" in rs[0] else assistant_totals(rs) for v, rs in groups.items() if rs
        },
    )


def batches(row):
    """相邻两次发送的角色数差值。缺少精确观测或跨交付时不推断。"""
    shapes = row.get("request_shapes")
    if shapes is None:
        return []
    rounds = row.get("rounds", [row])
    require(len(shapes) == sum(len(t["records"]) for t in rounds), "请求数与记录不符")
    require(all(len(s) == 3 and all(type(n) is int and n >= 0 for n in s) for s in shapes), "请求结构异常")
    offset = 0
    observed = []
    for i, t in enumerate(rounds, 1):
        for j, q in enumerate(t["records"][:-1]):
            n = len(q["calls"])
            if n < 2:
                continue
            before, after = shapes[offset + j : offset + j + 2]
            assistants, tools, reasoning = (b - a for a, b in zip(before, after, strict=True))
            if tools == n and assistants in (1, n) and reasoning > 0:
                observed.append(dict(turn=i, request=j + 1, calls=n, assistants=assistants, reasoning_chars=reasoning))
        offset += len(t["records"])
    return observed


def compare(rows):
    index = {(r["provider"], r["arm"], r["case"], r["sample"]): r for r in rows}
    require(len(index) == len(rows), "重复测量")
    stress = {}
    for k, r in index.items():
        n = verify(r)
        if n is not None:
            stress["/".join(map(str, k))] = n
    result = {}
    for provider, arms in ARMS.items():
        data = {(v, c, i): r for (p, v, c, i), r in index.items() if p == provider}
        require(all((a, c, 1) in data for a in arms for c in assistant.CASES), "缺少首次通用任务")
        require(all((a, c, 1) in data for a in arms for c in ORDERS), "缺少原始难题")
        spent = {}
        for arm in sorted({v for v, _, _ in data}):
            attempts = [t for (v, _, _), r in data.items() if v == arm for t in r.get("rounds", [r])]
            spent[arm] = dict(
                **known_usage(attempts),
                requests=sum(t["requests"] for t in attempts),
                known_seconds=round(sum(t["elapsed_s"] for t in attempts if t["elapsed_s"] is not None), 4),
                missing_elapsed=sum(t["elapsed_s"] is None for t in attempts),
                unfinished=sum(not t["done"] for t in attempts),
            )
        result[provider] = dict(
            original=pair(data, arms, ORDERS),
            first=pair(data, arms, ORDERS, first=True),
            extra=pair(data, arms, EXTRA),
            all_long=pair(data, arms, LONG),
            assistant=pair(data, arms, assistant.CASES),
            edits=pair(data, arms, assistant.EDIT),
            other=pair(data, arms, (*assistant.CHAT, *assistant.OTHER)),
            spent=spent,
        )
    observed = {"/".join(map(str, k)): items for k, r in index.items() if (items := batches(r))}
    return dict(**result, stress=stress, parallel=observed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path, default=ARCHIVE, nargs="?")
    print(json.dumps(compare(read_rows(parser.parse_args().data)), ensure_ascii=False, indent=2))
