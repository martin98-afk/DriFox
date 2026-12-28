"""六端长推理的离线核验。只依赖保存的文件和上游计量，不调用任何模型。"""

import argparse
import hashlib
import json
from pathlib import Path

from .challenge_stress import grade_stress
from .cross_meter import MESSAGES_URL, URL
from .cross_report import known_usage, read_rows, require
from .cross_runtime import MODEL, ORDERS, interrupted, prepare, score, summarize
from .long_runtime import AGENTS, CONTINUE, MAX_REQUESTS, MAX_TURNS, OUTPUT


def verify_run(run, *, endpoint=URL, allow_quota_stop=False):
    name, case = run["client"], run["case"]
    key = f"{case}/{name}"
    require(name in AGENTS and case in ORDERS, key)
    task, question, _, digest = prepare(case, run["seed"])
    quota_stop = allow_quota_stop and not run["closed"]
    require((run["closed"] or quota_stop) and run["rounds"], key + " 未完成")
    require(run["model"] == MODEL and run["digest"] == digest, key + " 题面或模型有误")
    require(run["endpoint"] == (MESSAGES_URL if name == "claude" else endpoint), key + " 渠道有误")
    turn = 1
    retry = 0
    for i, r in enumerate(run["rounds"]):
        label = f"{key}/{turn}/{retry}"
        require(1 <= turn <= MAX_TURNS and (turn, retry) == (r["turn"], r["retry"]), label + " 轮号有误")
        prompt = question + (CONTINUE if turn > 1 else "")
        require(r["prompt_hash"] == hashlib.sha256(prompt.encode()).hexdigest(), label + " 提示有误")
        records = r["records"]
        require(0 < len(records) <= MAX_REQUESTS, label + " 请求数有误")
        for q in records:
            require(q.get("model", MODEL) == MODEL and q.get("upstream_limit") == OUTPUT, label + " 回执上限或模型有误")
            require((q.get("protocol") == "messages") == (name == "claude"), label + " 协议有误")
            require(
                0 <= q["start"] < r["elapsed_s"] and q["start"] <= q.get("end", r["elapsed_s"]), label + " 计时无效"
            )
            if q.get("finish") and not q.get("error"):
                require(summarize([q])["metered"], label + " 回执无效")
        expected = {**score(task, r["source"]), **summarize(records)}
        for k, v in expected.items():
            require(r[k] == v, label + " " + k)
        if name == "codex" and r["metered"] and r.get("cli_usage"):
            u = r["cli_usage"]
            require((u["input_tokens"], u["output_tokens"]) == (r["input"], r["output"]), label + " 双端用量不符")
        complete = bool(r["done"] and records[-1].get("finish") == "stop")
        passed = bool(complete and r["intact"] and r["valid"] and r["score"] == 32)
        again = interrupted(r) and not complete and retry < 2
        require((r["complete"], r["passed"], r["network_retry"]) == (complete, passed, again), label + " 终态无效")
        last = i == len(run["rounds"]) - 1
        if last and quota_stop:
            require(
                not complete and records[-1].get("http") == 429 and records[-1].get("rejected"),
                label + " 缺少限额拒绝回执",
            )
        else:
            require(last == (not again and (passed or not r["intact"] or turn == MAX_TURNS)), label + " 停止条件有误")
        if again:
            retry += 1
        else:
            turn += 1
            retry = 0
    if task.language != "json":
        return sum(grade_stress(case, run["rounds"][-1]["source"]).values())
    return None


def totals(runs) -> dict:
    rows = [r for run in runs for r in run["rounds"]]
    records = [q for r in rows for q in r["records"]]
    first = [next(r for r in run["rounds"] if not r["network_retry"]) for run in runs]
    last = [run["rounds"][-1] for run in runs]
    usage = known_usage(rows)
    return dict(
        tasks=len(runs),
        first_pass=sum(r["passed"] for r in first),
        passed=sum(r["passed"] for r in last),
        first_score=sum(r["score"] for r in first),
        score=sum(r["score"] for r in last),
        turns=sum(r["turn"] for r in last),
        retries=sum(r["network_retry"] for r in rows),
        main_calls=sum(bool(q.get("tools")) for q in records),
        requests=len(records),
        tool_calls=sum(len(q["calls"]) for q in records),
        seconds=round(sum(r["elapsed_s"] for r in rows), 4),
        tokens=usage["known_tokens"] if usage["missing_receipts"] == 0 else None,
        **usage,
    )


def compare(runs) -> dict:
    data = {(r["case"], r["client"]): r for r in runs}
    expected = {(c, a) for c in ORDERS for a in AGENTS}
    require(len(data) == len(runs) and set(data) == expected, "有重复或缺失的测量")
    require(len({r["seed"] for r in runs}) == 1, "种子不一致")

    def batch(cases):
        return {name: totals([data[c, name] for c in cases]) for name in AGENTS}

    common = [c for c in ORDERS if all(data[c, a]["rounds"][-1]["passed"] for a in AGENTS)]
    return dict(
        all=batch(ORDERS),
        common=common,
        paired=batch(common) if common else None,
        cases={c: batch([c]) for c in ORDERS},
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    runs = read_rows(parser.parse_args().data)
    result = compare(runs)
    stress = {}
    for run in runs:
        val = verify_run(run)
        if val is not None:
            stress.setdefault(run["case"], {})[run["client"]] = val
    print(json.dumps({**result, "extra_per_64": stress}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
