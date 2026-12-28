"""Fox 前后对照。重跑本地判分并核对计量，首次交付和最终交付分开汇总。"""

import argparse
import json
from pathlib import Path

from .challenge_transfer import transfer
from .cross_report import read_rows, require
from .cross_runtime import MODEL, ORDERS, score, summarize
from .fox_transfer import prepare_extra
from .long_report import totals, verify_run
from .long_runtime import MAX_REQUESTS, OUTPUT

ARCHIVE = Path(__file__).with_name("fox-delivery-20261228.jsonl")
INTERACTIONS = Path(__file__).with_name("fox-edit-20261228.jsonl")
EXTRA = ("packing", "tariff", "revision")
ARMS = ("before", "after", "v2", "v3", "v4")


def verify_transfer(run):
    case = run["case"]
    require(case in EXTRA and run["closed"] and len(run["rounds"]) == 1, case + " 阶段不完整")
    task, _, digest = prepare_extra(case)
    require(run["digest"] == digest, case + " 题面不匹配")
    r = run["rounds"][0]
    records = r["records"]
    require(r["turn"] == 1 and r["retry"] == 0 and not r["network_retry"], case + " 补轮")
    require(0 < len(records) <= MAX_REQUESTS, case + " 请求数")
    for q in records:
        require(q["upstream_limit"] == OUTPUT and q["model"] == MODEL, case + " 配置")
        # 与 long_report 相同。上游流在转发最后一个块后才关闭，客户端这时可能已经交付。
        require(0 <= q["start"] < r["elapsed_s"] and q["start"] <= q["end"], case + " 时间")
    for k, value in {**score(task, r["source"]), **summarize(records)}.items():
        require(r[k] == value, case + " " + k)
    require(r["metered"] and r["done"] and r["complete"] and records[-1]["finish"] == "stop", case + " 终态")
    require(r["passed"] == (r["intact"] and r["valid"] and r["score"] == 32), case + " 通过标记")
    return score(transfer(case, seed=93), r["source"])["score"]


def measures(runs) -> dict:
    # 首次交付含其之前的传输重试，绝不把后续得分较低的交付剔除。
    first = [dict(run, rounds=[r for r in run["rounds"] if r["turn"] == 1]) for run in runs]
    summary = totals(runs)
    records = [q for run in runs for r in run["rounds"] for q in r["records"]]
    return dict(
        first=totals(first),
        final=summary,
        **{
            k: sum(q[k] for q in records) if all(type(q.get(k)) is int for q in records) else None
            for k in ("input", "output", "cached", "reasoning")
        },
    )


def compare(runs):
    keys = {(run["arm"], run["case"]): run for run in runs}
    cases = (*ORDERS, *EXTRA)
    require(len(keys) == len(runs) and set(keys) == {(a, c) for a in ARMS for c in cases}, "版本或任务不完整")
    checks = {a: {} for a in ARMS}
    for (arm, case), run in keys.items():
        require(run["client"] == "fox" and run.get("seed", 17) == 17, "客户端或种子不符")
        checks[arm][case] = verify_run(run) if case in ORDERS else verify_transfer(run)
    common = [case for case in cases if all(keys[arm, case]["rounds"][-1]["passed"] for arm in ARMS)]

    def group(names):
        return {arm: measures([keys[arm, c] for c in names]) for arm in ARMS}

    return dict(
        original=group(ORDERS),
        extra=group(EXTRA),
        all=group(cases),
        paired=group(common) if common else None,
        common=common,
        additional_checks=checks,
        by_case={c: group([c]) for c in cases},
    )


def interactions(path: Path = INTERACTIONS):
    """核对编辑任务的文件和请求。另两道开放式对话只核对协议与工具，正文供人工复核。"""
    meta, *rows = read_rows(path)
    require(meta["model"] == MODEL, "模型不符")
    edits = ("poster", "deletion", "roster")
    direct = ("notice", "analysis")
    expected = {(arm, case) for arm in ("bchat", "schat", "fchat") for case in edits}
    expected |= {(arm, case) for arm in ("bchat", "vchat", "fchat") for case in direct}
    keys = {(r["arm"], r["case"]): r for r in rows}
    require(expected == set(keys) and len(rows) == len(expected), "编辑或通用对话缺少配对")
    result = {}
    for (arm, case), r in keys.items():
        ref = keys["bchat", case]
        require(r["prompt"] == ref["prompt"] and not r["delivery_hint"], case + " 提示不符")
        require(r["requires_replacement"] == (arm in ("schat", "fchat")), case + " 必填参数不符")
        require(r["metered"] and all(q["upstream_limit"] == OUTPUT for q in r["records"]), case + " 计量缺失")
        for k, v in summarize(r["records"]).items():
            require(r[k] == v, case + " " + k)
        if case in edits:
            require((r["expected"], r["original"]) == (ref["expected"], ref["original"]), case + " 题面不一致")
            require(r["exact"] == (r["delivered"] == ref["expected"]), case + " 逐字比对")
            require(all(t[0] in ("read", "edit") for t in r["tools"]), case + " 工具越界")
        else:
            require(r["done"] and r["answer"] and not r["tools"], case + " 非预期工具或中断")
    for arm in ("bchat", "schat", "fchat"):
        batch = [keys[arm, c] for c in edits]
        result[arm] = dict(
            passed=sum(x["done"] and x["exact"] for x in batch),
            failed_edits=sum(t == "edit" and not ok for x in batch for t, ok in x["tools"]),
            requests=sum(x["requests"] for x in batch),
            seconds=round(sum(x["elapsed_s"] for x in batch), 4),
            tokens=sum(x["tokens"] for x in batch),
        )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path, default=ARCHIVE, nargs="?")
    result = compare(read_rows(parser.parse_args().data))
    result["edits"] = interactions()
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
