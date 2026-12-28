"""对 2026-12-28 六端快照离线复核，用每个智能体自己的第二题程序检查第五题。"""

from collections import Counter
import copy
import json
from pathlib import Path
from typing import TypedDict

from .challenge_regression import LIMITS, inspect_tests
from .challenge_stress import grade_stress
from .cross_report import read_rows, require
from .cross_runtime import MODEL, ORDERS, prepare, score, summarize
from .long_report import totals, verify_run
from .long_runtime import AGENTS, OUTPUT
from .mode_box import execute

DATA = Path(__file__).with_name("long-deepseek-20261228.jsonl")


def _busy_seconds(row):
    """代理收到请求至结束的区间并集，裁到客户端退出时刻，避免并行请求重复计时。"""
    right = total = 0.0
    for q in sorted(row["records"], key=lambda x: x["start"]):
        end = min(q["end"], row["elapsed_s"])
        total += max(0.0, end - max(q["start"], right))
        right = max(right, end)
    return total


def profile(runs):
    summary = totals(runs)
    require(not summary["missing_receipts"], "存在未计量请求")
    rows = [r for run in runs for r in run["rounds"]]
    records = [q for r in rows for q in r["records"]]
    require(all(type(q.get(k)) is int for q in records for k in ("cached", "reasoning")), "缺少明细")
    entered = sum(q["input"] for q in records)
    cached = sum(q["cached"] for q in records)
    busy = sum(_busy_seconds(r) for r in rows)
    return dict(
        **summary,
        input=entered,
        cached=cached,
        uncached=entered - cached,
        output=sum(q["output"] for q in records),
        reasoning=sum(q["reasoning"] for q in records),
        first_inputs=[next(q["input"] for q in r["records"] if q["tools"]) for r in rows],
        single_tool=sum(len(q["calls"]) == 1 for q in records),
        multi_tool=sum(len(q["calls"]) > 1 for q in records),
        peak_input=max(q["input"] for q in records),
        proxy_seconds=round(busy, 4),
        outside_proxy_seconds=round(summary["seconds"] - busy, 4),
    )


def after_write(row):
    """以首次发出 write 的响应尾部为界。不推断命令用途或首次产物的正确性。"""
    records = row["records"]
    index = next(i for i, q in enumerate(records) if "write" in q["calls"])
    tail = records[index + 1 :]
    return dict(
        requests=len(tail),
        commands=sum(q["calls"].count("bash") for q in tail),
        seconds=round(row["elapsed_s"] - records[index]["end"], 4),
        tokens=sum(q["total"] for q in tail),
    )


class Handover(TypedDict):
    changes: int
    states: dict[str, int]


class Example(TypedDict):
    before: int
    after: int
    events: int
    extra: list[str]
    handover: Handover


def before_handover(source, payload) -> Handover:
    """只用题面和该端交付的 solve。截断到交接前，按交接时钟结算过期项。"""
    inputs, markers = [], []
    for case in payload["tests"]:
        leaders, closed, prefix = {}, set(), []
        for event in sorted(case["events"], key=lambda e: (e[0], e[1])):
            t, _, run, op, name, *_ = event
            if t > case["now"]:
                break
            if run not in closed:
                if op == "end":
                    closed.add(run)
                elif op == "lead":
                    if run in leaders and leaders[run] != name:
                        inputs.append(dict(**LIMITS, now=t, events=list(prefix)))
                        markers.append((t, run))
                    leaders[run] = name
            prefix.append(event)
    counts = Counter()
    for (t, run), result in zip(markers, execute("js", source, inputs), strict=True):
        require("value" in result, "交接前回放失败")
        states = {
            "waiting" if status == "ready" and at > t else status
            for team, _, status, _, _, at, _ in result["value"]
            if team == run
        }
        counts.update(states)
    return Handover(changes=len(markers), states=dict(sorted(counts.items())))


def fox_example(source, payload) -> Example:
    """已知漏检项后的反事实示例。只改内存副本，不参与原榜单和真实请求。"""
    candidate = copy.deepcopy(payload)
    events = candidate["tests"][6]["events"]
    require(events[9] == [6, 10, "H", "ack", "p", "pp1"], "示例与快照不匹配")
    require(events[13] == [2, 14, "H", "take", "d", "A", "d2"], "示例与快照不匹配")
    events[9][0] = 5
    events[13] = [5, 14, "H", "lead", "B"]
    before, after = inspect_tests(payload), inspect_tests(candidate)
    hits = {key for key, cases in before.hits.items() if cases}
    new = {key for key, cases in after.hits.items() if cases}
    require(before.clean and after.clean and before.spent == after.spent == 100, "格式或事件数异常")
    require(new - hits == {"backoff", "doneowner"} and hits <= new and len(new) == 32, "未保留原覆盖")
    return Example(
        before=len(hits),
        after=len(new),
        events=after.spent,
        extra=sorted(new - hits),
        handover=before_handover(source, candidate),
    )


def hook_pairs(rows):
    """单独复算 Hook 对照。连接异常保留原始记录，两端完整退出才算配对。"""
    arms = ("base", "trial")
    pairs = {}
    for r in rows:
        key = (r["case"], r["pair"])
        pair = pairs.setdefault(key, {})
        arm = r["arm"]
        require(arm in arms and arm not in pair, "重复或未知实验组")
        task, _, _, digest = prepare(r["case"], r["seed"])
        require(digest == r["digest"] and r["intact"], "题面有变化")
        records = r["records"]
        require(len(r["shapes"]) == len(records) > 0, "请求计数有误")
        for q in records:
            require(q.get("model", MODEL) == MODEL and q["upstream_limit"] == OUTPUT, "模型或输出上限有误")
        expected = {**summarize(records), **score(task, r["source"])}
        if task.language == "sql" and r["source"]:
            expected["extra"] = sum(grade_stress(r["case"], r["source"]).values())
        require(all(r[k] == v for k, v in expected.items()), "回执或分数不符")
        if r["done"] and r["metered"] and records[-1].get("finish") == "stop":
            require(any(s["normal"] for s in r["shapes"]), "未收到收尾提醒")
            require(any(s["hint"] for s in r["shapes"]) == (arm == "trial"), "实验提示不符")
            pair[arm] = r
        else:
            pair[arm] = None
    valid = []
    for key, pair in pairs.items():
        require(set(pair) == set(arms), "缺少实验组")
        if all(pair.values()):
            require(pair["base"]["digest"] == pair["trial"]["digest"], "配对题面有变化")
            valid.append(key)
    result: dict[str, object] = {"complete_pairs": valid, "excluded": [k for k in pairs if k not in valid]}
    for arm in arms:
        sample = [pairs[k][arm] for k in valid]
        result[arm] = {k: round(sum(r[k] for r in sample), 4) for k in ("requests", "tokens", "score", "elapsed_s")}
    return result


def main():
    rows = read_rows(DATA)
    index = {(r["client"], r["case"]): r for r in rows}
    keys = {(a, c) for a in AGENTS for c in ORDERS} - {("codex", "regression")}
    require(len(rows) == len(index) and set(index) == keys, "快照缺失或重复")
    for run in rows:
        extra = verify_run(run)
        require(extra == (64 if run["case"] in ("billing", "mail", "release") else None), "追加样本未通过")
    results = {}
    for agent in AGENTS:
        common = [index[agent, c] for c in ORDERS if c != "regression"]
        require(all(r["rounds"][0]["passed"] for r in common), "共同通过题发生变化")
        entry: dict[str, object] = {"common": profile(common)}
        results[agent] = entry
        if (agent, "regression") not in index:
            continue
        challenge = index[agent, "regression"]
        entry["regression"] = profile([challenge])
        entry["overall"] = profile([*common, challenge])
        entry["milestones"] = [
            totals([*common, {"rounds": challenge["rounds"][:n]}]) for n in range(1, len(challenge["rounds"]) + 1)
        ]
        source = index[agent, "mail"]["rounds"][-1]["source"]
        entry["attempts"] = [
            dict(
                score=r["score"],
                failed=r["failed"],
                calls=sum(bool(q["tools"]) for q in r["records"]),
                seconds=r["elapsed_s"],
                tokens=r["tokens"],
                handover=before_handover(source, json.loads(r["source"])),
            )
            for r in challenge["rounds"]
        ]
        if agent == "fox":
            entry["after_write"] = {
                c: after_write(index[agent, c]["rounds"][0]) for c in ("billing", "mail", "release")
            }
            entry["example"] = fox_example(source, json.loads(challenge["rounds"][-1]["source"]))
    results["hook_check"] = hook_pairs(read_rows(DATA.with_name("fox-hook-check-20261228.jsonl")))
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
