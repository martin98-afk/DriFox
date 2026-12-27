"""收集可复核的会话模式证据。丢弃原回答、模型上下文、临时目录、凭据与会话 ID。"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from functools import lru_cache
from pathlib import Path
from statistics import mean

from benchmarks.harness.challenge_regression import inspect_tests
from benchmarks.harness.challenge_stress import grade_stress
from benchmarks.harness.challenge_suite import PATHS, make, same, series


def _read(path):
    return json.loads(Path(path).read_bytes())


@lru_cache(maxsize=12)
def _task(case, seed):
    return make(case, seed)


@lru_cache(maxsize=160)
def score_source(case, seed, source):
    task = _task(case, seed)
    result = task.grade(source)
    return sum(result.values()), [k for k, v in result.items() if not v]


def sanitized_trace(task, result, trace):
    parent = result.get("parent")
    aliases = {parent: "主会话", **{sid: role for role, sid in result.get("members", {}).items()}}
    for e in trace["events"]:
        if e["ok"] and e["tool"] == "create_thread" and e.get("child"):
            aliases.setdefault(e["child"], "线程" + str(len(aliases)))
    files = {*task.files, task.artifact, "scratch.js", "checks.json", ""}
    events = []
    epoch = result["start"]
    for row in trace["events"]:
        actor = "子代理" if row["sub"] else aliases.get(row["session"], "其他")
        events.append(
            {
                "at": round(row["time"] - epoch, 4),
                "actor": actor,
                "tool": row["tool"],
                "file": row["file"] if row["file"] in files else "其他",
                "ok": row["ok"],
                "action": row.get("action", "") if row["tool"] in {"team_manage", "team_task"} else "",
            }
        )
    requests = []
    for req in trace["requests"]:
        if req.get("follow_up"):
            continue
        requests.append(
            {
                "at": round(req["start"] - epoch, 4),
                "end": round(req["end"] - epoch, 4),
                **{
                    k: req.get(k)
                    for k in ("status", "model", "prompt", "completion", "cached", "title", "tools", "error")
                },
            }
        )
    return events, requests


def _versions(task, seed, record, events):
    # 以成功的落盘回执为准。子代理只能看到合并标记，不臆测两次写入的具体子代理。
    writes = [r for r in events if r["ok"] and r["tool"] == "write" and r["file"] == task.artifact]
    versions = []
    for attempt in record["attempts"]:
        if attempt.get("file", task.artifact) != task.artifact:
            continue
        source = attempt["output"]
        at = round(attempt["time"] - record["start"], 4)
        match = min(writes, key=lambda e: abs(e["at"] - at), default=None)
        if match is None or abs(match["at"] - at) > 0.25:
            raise ValueError(f"{task.name} 无法匹配交付文件写入时间")
        writes.remove(match)
        who = match["actor"]
        score, missed = score_source(task.name, seed, source)
        last = versions[-1] if versions else None
        crossed = bool(last and who != last["actor"] and who != "其他" and last["actor"] != "其他")
        read_after_prior = bool(
            last
            and any(
                e["actor"] == who
                and e["file"] == task.artifact
                and e["ok"]
                and e["tool"] == "read"
                and last["time"] <= e["at"] < at
                for e in events
            )
        )
        feedback = attempt.get("public")
        public_ok = None
        if isinstance(feedback, list):
            public_ok = bool(feedback) and all(
                "value" in item and same(item["value"], item["expected"]) for item in feedback
            )
        versions.append(
            {
                "time": at,
                "actor": who,
                "public_ok": public_ok,
                "score": score,
                "missed": missed,
                "code": source,
                "changed": not last or last["code"] != source,
                "other_writer_no_read": crossed and not read_after_prior,
            }
        )
    if writes or (versions[-1]["code"] if versions else "") != record["output"]:
        raise ValueError(f"{task.name} 版本记录与最终文件有差异，需单独复查")
    return versions


def summarize(path, seed, *, stress=True):
    path = Path(path)
    record = _read(path / "score.json")
    task = _task(record["case"], seed)
    events, requests = sanitized_trace(task, record, _read(path / "trace.json"))
    versions = _versions(task, seed, record, events)
    score, missed = score_source(task.name, seed, record["output"])
    if record["score"] != score:
        raise ValueError(f"{path.name} 隐藏分数复算不同")
    if len(requests) != record["requests"]:
        raise ValueError("计量不全")
    data = {
        k: record[k]
        for k in (
            "mode",
            "case",
            "elapsed",
            "stop",
            "score",
            "passed",
            "mode_ok",
            "ui_ok",
            "transport_ok",
            "inputs_preserved",
            "requests",
            "approvals",
            "first_file",
            "usage",
        )
    }
    data["seed"] = seed
    data["id"] = f"r{seed}-{data['case']}-{data['mode']}"
    data["format_ok"] = record.get("format_ok", True)
    data["exit_checks"] = record.get("exit_fields")
    data["exit_ok"] = record.get("exit_ok")
    data["mode_work"] = {
        "sub_calls": sorted(record.get("sub_calls", {}).values()),
        "sub_finished": len(record["sub_finished"]),
        "sub_notices": record["sub_notices"],
        "tasks": [[t["owner"], t["status"]] for t in record.get("tasks", [])],
    }
    data["missed"] = missed
    data["versions"] = versions
    log = path / "all.log"
    data["blocked"] = (
        re.findall(
            r"\[ToolExecutor\] PreToolUse hook BLOCK: ([a-zA-Z0-9_]+), output=本次仅允许读样本",
            log.read_text(encoding="utf-8", errors="replace"),
        )
        if log.is_file()
        else []
    )
    data["calls"] = requests
    data["events"] = events
    data["tokens"] = (
        sum(data["usage"][key] for key in ("prompt", "completion"))
        if all(data["usage"][k] is not None for k in ("prompt", "completion"))
        else None
    )
    data["first_perfect"] = next((v["time"] for v in versions if v["score"] == 32), None)
    data["first_score"] = versions[0]["score"] if versions else 0
    data["delivered"] = bool(score == 32 and data["format_ok"] and data["inputs_preserved"])
    data["complete"] = bool(
        data["delivered"]
        and data["stop"] == "idle"
        and data["mode_ok"]
        and data["transport_ok"]
        and not data["approvals"]
    )
    if stress and task.name in {"mail", "billing", "release"}:
        other = grade_stress(task.name, record["output"])
        data["stress_missed"] = [k for k, v in other.items() if not v]
        data["stress"] = sum(other.values())
    if task.name == "regression":
        try:
            suite = json.loads(record["output"])
        except ValueError:
            suite = {}
        portfolio = inspect_tests(suite)
        data["portfolio"] = {
            "n": len(portfolio.valid),
            "spent": portfolio.spent,
            "invalid": portfolio.invalid,
            "exposed": portfolio.hits,
        }
    return data


def at_limit(row, seconds):
    """事后观察到该时刻最后写入的版本。不能当作重新给定这一时间限制时的模型表现。"""
    return next((v["score"] for v in reversed(row["versions"]) if v["time"] <= seconds), 0)


def check_record(row, *, stress=True):
    """原始记录中的协作和界面结论用作观测值。按交付物重新运行判分，独立加总请求用量。"""
    ident = row["id"]
    task = _task(row["case"], row["seed"])

    def require(value, label):
        if not value:
            raise ValueError(f"{ident} {label}")

    require(ident == f"r{row['seed']}-{task.name}-{row['mode']}", "编号")
    require(row["mode"] in PATHS and row["seed"] in (1, 2), "模式或轮次")
    require(len(row["calls"]) == row["requests"], "模型请求数")
    for field in ("prompt", "completion", "cached"):
        values = [r[field] for r in row["calls"]]
        total = sum(values) if all(v is not None for v in values) else None
        require(total == row["usage"][field], field)
    require(
        row["tokens"]
        == (
            sum(row["usage"][key] for key in ("prompt", "completion"))
            if all(row["usage"][key] is not None for key in ("prompt", "completion"))
            else None
        ),
        "总 token",
    )
    codes = row["versions"]
    for entry in codes:
        n, missing = score_source(task.name, row["seed"], entry["code"])
        require(n == entry["score"] and missing == entry["missed"], "版本得分")
    final_code = codes[-1]["code"] if codes else ""
    n, missing = score_source(task.name, row["seed"], final_code)
    require((n, missing) == (row["score"], row["missed"]), "最终分数")
    require(row["first_score"] == (codes[0]["score"] if codes else 0), "第一版")
    require(row["first_perfect"] == next((v["time"] for v in codes if v["score"] == 32), None), "首次全过")
    if task.validate:
        require(row["format_ok"] == task.validate(final_code), "交付格式")
    require(row["delivered"] == (n == 32 and row["format_ok"] and row["inputs_preserved"]), "交付是否合格")
    complete = (
        row["delivered"] and row["mode_ok"] and row["stop"] == "idle" and row["transport_ok"] and not row["approvals"]
    )
    require(row["complete"] == complete and row["passed"] == (complete and row["ui_ok"]), "整体验收")
    if stress and "stress" in row:
        results = grade_stress(task.name, final_code)
        require(
            row["stress"] == sum(results.values()) and row["stress_missed"] == [k for k, v in results.items() if not v],
            "扩展用例",
        )


def paired(rows):
    groups = Counter((r["case"], r["seed"]) for r in rows if r["complete"])
    return [r for r in rows if groups[(r["case"], r["seed"])] == len(PATHS)]


def describe(rows):
    common = paired(rows)

    def mean_of(data, field):
        return round(mean(x[field] for x in data), 3) if data and all(r[field] is not None for r in data) else None

    results = {}
    for mode in PATHS:
        items = [r for r in rows if r["mode"] == mode]
        ok = [r for r in items if r["complete"]]
        peers = [r for r in common if r["mode"] == mode]
        if not items:
            continue
        results[mode] = {
            "runs": len(items),
            "correct": sum(r["delivered"] for r in items),
            "complete": len(ok),
            "route": sum(r["mode_ok"] for r in items),
            "strict": sum(r["passed"] for r in items),
            "score": sum(r["score"] for r in items),
            "quality": round(100 * mean(r["score"] for r in items) / 32, 3),
            "elapsed": mean_of(items, "elapsed"),
            "tokens": mean_of(items, "tokens"),
            "success_time": mean_of(ok, "elapsed"),
            "success_tokens": mean_of(ok, "tokens"),
            "pairs": len(peers),
            "pair_time": mean_of(peers, "elapsed"),
            "pair_tokens": mean_of(peers, "tokens"),
            "pair_file": mean_of(peers, "first_perfect"),
            "first_score": sum(r["first_score"] for r in items),
            "improved": sum(r["first_score"] < r["score"] for r in items),
            "regressed": sum(r["first_score"] > r["score"] for r in items),
            "overwrites": sum(any(a["other_writer_no_read"] for a in r["versions"]) for r in items),
        }
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--check", type=Path, help="用 QuickJS 和 SQLite 重验可信归档中的交付文件")
    source.add_argument("--source", type=Path, help="challenge_run --matrix 创建的目录")
    parser.add_argument("--out", type=Path, help="输出不含上下文和密钥的 JSONL。对外分享前仍需审阅模型生成的代码")
    parser.add_argument("--suite", choices=["all", "core", "regression"], default="all")
    parser.add_argument("--rounds", type=int, choices=[1, 2], default=2)
    args = parser.parse_args()
    expected = [(seed, name, mode) for seed, name, mode in series(args.rounds, args.suite)]
    if args.check:
        if args.out:
            parser.error("--out 仅可与 --source 同时使用")
        rows = [json.loads(line) for line in args.check.read_text(encoding="utf-8").splitlines()]
        if [(r["seed"], r["case"], r["mode"]) for r in rows] != expected:
            raise ValueError("记录与题目、轮次、顺序不符")
        for r in rows:
            check_record(r)
    else:
        if not args.out or args.out.exists():
            parser.error("为 --out 指定一个新的 JSONL 文件")
        rows = [summarize(args.source / f"r{seed}-{name}-{mode}", seed) for seed, name, mode in expected]
        from tools.eol_guard import write_text_keep_eol as write

        write(args.out, "".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n" for r in rows))
    print("复核记录数", len(rows))
    print(json.dumps(describe(rows), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
