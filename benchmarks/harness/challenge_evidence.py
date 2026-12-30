"""收集可复核的会话模式证据。丢弃原回答、模型上下文、临时目录、凭据与会话 ID。"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from functools import lru_cache
from pathlib import Path
from statistics import mean

from benchmarks.harness.challenge_project import Project, timeline
from benchmarks.harness.challenge_regression import inspect_tests
from benchmarks.harness.challenge_stress import grade_stress
from benchmarks.harness.mode_box import execute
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
    aliases = {parent: "主会话", **{sid: role for role, sid in (result.get("members") or {}).items()}}
    subs = {}
    for e in trace["events"]:
        if e["tool"] == "subagent" and e.get("child"):
            subs.setdefault(e["child"], "子任务" + str(len(subs) + 1))
        if e["ok"] and e["tool"] == "create_thread" and e.get("child"):
            aliases.setdefault(e["child"], "线程" + str(len(aliases)))
    for key in result["sub_finished"]:
        subs.setdefault(key, "子任务" + str(len(subs) + 1))
    files = {*task.files, task.artifact, "scratch.js", "checks.json", ""}
    if isinstance(task, Project):
        files.update(task.parts)
        files.update(task.deliveries.values())
    events = []
    epoch = result["start"]
    for row in trace["events"]:
        actor = "子代理" if row["sub"] else aliases.get(row["session"], "其他")
        child = row.get("child")
        dest = (subs if row["tool"] == "subagent" else aliases).get(child, "其他") if child else ""
        events.append(
            {
                "at": round(row["time"] - epoch, 4),
                "actor": actor,
                "child": dest,
                "agent": row.get("agent") if row.get("agent") in {"build", "review", "plan"} else "",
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
                "end": round(req["end"] - epoch, 4) if req.get("end") is not None else None,
                **{
                    k: req.get(k)
                    for k in ("status", "model", "prompt", "completion", "cached", "title", "tools", "error")
                },
            }
        )
    work = {
        "parent": aliases[parent],
        "members": list(result.get("members") or {}),
        "sub_finished": [subs[sid] for sid in result["sub_finished"]],
        "sub_calls": {subs[sid]: n for sid, n in result.get("sub_calls", {}).items()},
        "sub_notices": result["sub_notices"],
        "sub_errors": result.get("sub_errors", 0),
        "tasks": [[t["owner"], t["status"]] for t in result.get("tasks", [])],
    }
    return events, requests, work


def _replay_dispatch(task, row):
    work = row["mode_work"]
    observed = dict(
        parent=work["parent"],
        members={name: name for name in work["members"]},
        sub_finished=work["sub_finished"],
        sub_calls=work["sub_calls"],
        sub_notices=work["sub_notices"],
        sub_errors=work["sub_errors"],
        tasks=[dict(owner=o, status=s) for o, s in work["tasks"]],
    )
    events = [{**e, "sub": e["actor"] == "子代理", "session": e["actor"]} for e in row["events"]]
    return task.dispatched(row["mode"], events, observed)


def _portfolio(code):
    try:
        payload = json.loads(code)
    except ValueError:
        payload = {}
    report = inspect_tests(payload)
    return {
        "n": len(report.valid),
        "spent": report.spent,
        "invalid": report.invalid,
        "exposed": report.hits,
    }


@lru_cache(maxsize=160)
def _replay_examples(case, seed, source):
    task = _task(case, seed)
    if task.language == "json":
        return None
    outputs = execute(task.language, source, [e["input"] for e in task.examples])
    if any(row.get("error", "").startswith("runner:") for row in outputs):
        raise RuntimeError("公开数据复核进程异常")
    return bool(outputs) and all(
        "value" in row and same(row["value"], e["expected"]) for row, e in zip(outputs, task.examples, strict=True)
    )


def _version_links(events, artifact, versions):
    """用匿名化工具回执复核时间、写入者、相邻版本差异和读写先后关系。"""
    writes = [r for r in events if r["ok"] and r["tool"] == "write" and r["file"] == artifact]
    edits = []
    for i, v in enumerate(versions):
        at = v["time"]
        match = min(writes, key=lambda e: abs(e["at"] - at), default=None)
        if match is None or abs(match["at"] - at) > 0.25:
            raise ValueError(f"{artifact} 无法匹配交付文件写入时间")
        writes.remove(match)
        who = match["actor"]
        last = edits[-1] if edits else None
        crossed = bool(last and who != last["actor"] and who != "其他" and last["actor"] != "其他")
        read_after_prior = bool(
            last
            and any(
                e["actor"] == who
                and e["file"] == artifact
                and e["ok"]
                and e["tool"] == "read"
                and last["time"] <= e["at"] < at
                for e in events
            )
        )
        if last and last["time"] > at:
            raise ValueError(f"{artifact} 版本未按时间排列")
        edits.append(
            {
                "time": at,
                "actor": who,
                "changed": not i or versions[i - 1]["code"] != v["code"],
                "other_writer_no_read": crossed and not read_after_prior,
            }
        )
    if writes:
        raise ValueError(f"{artifact} 存在未匹配的写入记录")
    return edits


def _versions(task, seed, record, events):
    # 以成功的落盘回执为准。子代理只能看到合并标记，不臆测两次写入的具体子代理。
    versions = []
    for attempt in sorted(record["attempts"], key=lambda a: a["time"]):
        if attempt.get("file", task.artifact) != task.artifact:
            continue
        source = attempt["output"]
        at = round(attempt["time"] - record["start"], 4)
        score, missed = score_source(task.name, seed, source)
        feedback = attempt.get("public")
        public_ok = None
        if isinstance(feedback, list):
            public_ok = bool(feedback) and all(
                "value" in item and same(item["value"], item["expected"]) for item in feedback
            )
        versions.append(
            {
                "time": at,
                "public_ok": public_ok,
                "score": score,
                "missed": missed,
                "code": source,
            }
        )
    for v, link in zip(versions, _version_links(events, task.artifact, versions), strict=True):
        v.update(link)
    if (versions[-1]["code"] if versions else "") != record["output"]:
        raise ValueError(f"{task.name} 版本记录与最终文件有差异，需单独复查")
    return versions


def summarize(path, seed, *, stress=True):
    path = Path(path)
    record = _read(path / "score.json")
    task = _task(record["case"], seed)
    events, requests, work = sanitized_trace(task, record, _read(path / "trace.json"))
    if isinstance(task, Project):
        outputs = json.loads(record["output"])
        parts = {
            f: _artifact(t, task.variant, {**record, "output": outputs[f]}, events, stress)
            for f, t in task.parts.items()
        }
        versions = timeline(parts)
        content = dict(
            versions=versions,
            parts=parts,
            score=sum(u["score"] for u in parts.values()),
            missed=[f"{task.parts[f].name}/{key}" for f, part in parts.items() for key in part["missed"]],
        )
    else:
        content = _artifact(task, seed, record, events, stress)
        versions = content["versions"]
    if record["score"] != content["score"]:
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
    data["mode_work"] = work
    data["ui_checks"] = {
        k: record[k]
        for k in (
            "entry",
            "exit_elapsed",
            "board_rows",
            "former_member_open",
            "follow_up",
            "restored_agent",
            "ui_error",
        )
        if k in record
    }
    data.update(content)
    data["max_score"] = 96 if isinstance(task, Project) else 32
    log = path / "all.log"
    data["blocked"] = (
        re.findall(
            r"\[ToolResources\] PreToolUse hook BLOCK: ([a-zA-Z0-9_]+), output=本次仅允许读样本",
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
    data["first_perfect"] = next((v["time"] for v in versions if v["score"] == data["max_score"]), None)
    data["first_score"] = versions[0]["score"] if versions else 0
    data["delivered"] = bool(data["score"] == data["max_score"] and data["format_ok"] and data["inputs_preserved"])
    data["complete"] = bool(
        data["delivered"]
        and data["stop"] == "idle"
        and data["mode_ok"]
        and data["transport_ok"]
        and not data["approvals"]
    )
    return data


def _artifact(task, seed, record, events, stress) -> dict:
    versions = _versions(task, seed, record, events)
    score, missed = score_source(task.name, seed, record["output"])
    data: dict = dict(versions=versions, score=score, missed=missed)
    if stress and task.name in {"mail", "billing", "release"}:
        other = grade_stress(task.name, record["output"])
        data["stress_missed"] = [k for k, v in other.items() if not v]
        data["stress"] = sum(other.values())
    if task.name == "regression":
        data["portfolio"] = _portfolio(record["output"])
    return data


def retain_public(row):
    """事后回放。最后一版公开样例失败时，保留最近一次通过公开样例的文件。只读公开结果。"""
    versions = row["versions"]
    if not versions:
        return None
    if versions[-1].get("public_ok") is False:
        return next((v for v in reversed(versions) if v["public_ok"] is True), versions[-1])
    return versions[-1]


def retained_score(row):
    if "parts" in row:
        return sum(retained_score(part) for part in row["parts"].values())
    retained = retain_public(row)
    return retained["score"] if retained else 0


def best_available(row):
    """事后观察的最高隐藏分，只用于定位回退。运行时没有隐藏分数。"""
    return max((v["score"] for v in row["versions"]), default=0)


def at_limit(row, seconds):
    """事后观察到该时刻最后写入的版本。不能当作重新给定这一时间限制时的模型表现。"""
    return next((v["score"] for v in reversed(row["versions"]) if v["time"] <= seconds), 0)


def version_costs(row):
    """每次落盘前已发起的所有请求，按整次最终用量归集。流式重叠时包括后续输出。"""
    started = known = missing = 0
    calls = sorted(row["calls"], key=lambda c: c["at"])
    for version in row["versions"]:
        while started < len(calls) and calls[started]["at"] <= version["time"]:
            req = calls[started]
            started += 1
            known += (req["prompt"] or 0) + (req["completion"] or 0)
            missing += int(req["prompt"] is None or req["completion"] is None)
        yield version, started, known, missing


def at_budget(row, *, requests=None, tokens=None) -> tuple[int, int]:
    """回看预算内最后一版分数。缺用量时给出可能的最低和最高分，不能假设分数单调上升。"""
    if (tokens is None) == (requests is None):
        raise ValueError("分别指定请求数或 token 上限")
    low = high = 0
    for v, count, known, missing in version_costs(row):
        if (requests is not None and count > requests) or (tokens is not None and known > tokens):
            break
        if tokens is not None and missing:
            low, high = min(low, v["score"]), max(high, v["score"])
        else:
            low = high = v["score"]
    return low, high


def check_record(row, *, stress=True):
    """按匿名工具回执复核协作，按交付物重新运行判分，独立加总请求用量。界面以实测记录为准。"""
    ident = row["id"]
    task = _task(row["case"], row["seed"])

    def require(value, label):
        if not value:
            raise ValueError(f"{ident} {label}")

    require(ident == f"r{row['seed']}-{task.name}-{row['mode']}", "编号")
    require(row["mode"] in PATHS and row["seed"] in (1, 2), "模式或轮次")
    require(row["mode_ok"] == _replay_dispatch(task, row), "分工与回执")
    require(len(row["calls"]) == row["requests"], "模型请求数")
    for field in ("prompt", "completion", "cached"):
        values = [r[field] for r in row["calls"]]
        total = sum(values) if values and all(v is not None for v in values) else None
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
    transport = bool(row["calls"]) and all(
        r.get("status") == 200 and not r.get("error") and r.get("model") in {"hy4flash-free", "hy4-flash-free"}
        for r in row["calls"]
    )
    require(transport == row["transport_ok"], "请求状态")
    require(all((c["end"] >= c["at"]) if c["end"] is not None else not transport for c in row["calls"]), "请求时间")
    codes = row["versions"]
    maximum = 96 if isinstance(task, Project) else 32
    require(row["max_score"] == maximum, "总分")
    if isinstance(task, Project):
        require(set(row["parts"]) == set(task.parts), "交付文件清单")
        for file, part in task.parts.items():
            _check_artifact(part, task.variant, row["parts"][file], row["events"], stress, require)
        require(codes == timeline(row["parts"]), "多文件得分轨迹")
        require(row["score"] == sum(p["score"] for p in row["parts"].values()), "汇总得分")
        require(
            row["missed"]
            == [f"{task.parts[f].name}/{key}" for f, part in row["parts"].items() for key in part["missed"]],
            "汇总失分",
        )
        require(row["format_ok"], "项目交付标记")
    else:
        _check_artifact(task, row["seed"], row, row["events"], stress, require)
        final_code = codes[-1]["code"] if codes else ""
        require(row["format_ok"] == (task.validate is None or task.validate(final_code)), "交付格式")
    require(row["first_score"] == (codes[0]["score"] if codes else 0), "第一版")
    require(row["first_perfect"] == next((v["time"] for v in codes if v["score"] == maximum), None), "首次全过")
    require(
        row["delivered"] == (row["score"] == maximum and row["format_ok"] and row["inputs_preserved"]), "交付是否合格"
    )
    complete = (
        row["delivered"] and row["mode_ok"] and row["stop"] == "idle" and row["transport_ok"] and not row["approvals"]
    )
    require(row["complete"] == complete and row["passed"] == (complete and row["ui_ok"]), "整体验收")


def _check_artifact(task, seed, row, events, stress, require):
    codes = row["versions"]
    for entry, link in zip(codes, _version_links(events, task.artifact, codes), strict=True):
        require(all(entry[k] == v for k, v in link.items()), "落盘回执")
        require(entry["public_ok"] == _replay_examples(task.name, seed, entry["code"]), "公开样例")
        n, missing = score_source(task.name, seed, entry["code"])
        require(n == entry["score"] and missing == entry["missed"], "版本得分")
    final_code = codes[-1]["code"] if codes else ""
    n, missing = score_source(task.name, seed, final_code)
    require((n, missing) == (row["score"], row["missed"]), "最终分数")
    if task.name == "regression":
        require(row["portfolio"] == _portfolio(final_code), "测试集覆盖")
    if stress and task.name in {"mail", "billing", "release"}:
        require("stress" in row, "缺少扩展用例")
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
            "quality": round(100 * mean(r["score"] / r.get("max_score", 32) for r in items), 3),
            "elapsed": mean_of(items, "elapsed"),
            "tokens": mean_of(items, "tokens"),
            "success_time": mean_of(ok, "elapsed"),
            "success_tokens": mean_of(ok, "tokens"),
            "pairs": len(peers),
            "pair_time": mean_of(peers, "elapsed"),
            "pair_tokens": mean_of(peers, "tokens"),
            "pair_file": mean_of(peers, "first_perfect"),
            "first_score": sum(r["first_score"] for r in items),
            "peak_score": sum(best_available(r) for r in items),
            "retained_score": sum(retained_score(r) for r in items),
            "lost_perfect": sum(
                best_available(r) == r.get("max_score", 32) and r["score"] < r.get("max_score", 32) for r in items
            ),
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
    parser.add_argument("--suite", choices=["all", "core", "regression", "project"], default="all")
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
