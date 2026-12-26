"""能力管理页的本机学习记录。按一次调用路径排除，保留原始执行证据。"""

import re
import sqlite3
import time
from contextlib import closing
from collections import defaultdict

import orjson

from app.core.services import capability_learning as learning
from app.core.services import capability_quality as quality
from app.core.services import capability_lessons as lessons
from app.core.services import capability_methods as methods

_PAGE_SIZE = 8
_CRITERIA = {
    "mcp_status": "目标应用状态",
    "test": "测试摘要",
    "write": "文件回读",
    "image": "图像数据",
    "exit": "退出码",
    "read": "读取结果",
    "answer": "交付字段",
    "page": "结果完整性",
    "script": "子调用",
    "json": "JSON 字段",
    "contains": "文本片段",
    "exit_zero": "退出码",
    "written": "文件回读",
}


def _summary(stamp, scope, event, trace, excluded):
    reason = quality.negative(event)
    if reason:
        label = quality.REASONS[reason]
    elif quality.evidence(event) == "verified":
        label = "各步验收通过，已交付"
    elif event.get("check") == "verified":
        label = "本步验收通过"
    elif event.get("check") == "observed":
        label = "已核对操作，任务未确认"
    else:
        label = "仅调用成功"
    return dict(
        trace=trace,
        scope=scope[:8],
        time=time.strftime("%m-%d %H:%M:%S", time.localtime(stamp)),
        name=event["key"][1],
        origin={"direct": "直接调用", "discovery": "检索或提示"}.get(event.get("origin"), ""),
        criterion=_CRITERIA.get(event.get("criterion"), ""),
        status=label,
        chain=[part["key"][1] for part in event.get("chain", [])],
        ok=bool(event["ok"]),
        excluded=trace in excluded,
        auxiliary=learning.is_auxiliary(scope, event),
    )


def _timeline(group, method=False):
    """单次路径按实际执行顺序展示。改选和复核只从同一步的有序证据推导。"""
    failed = {}
    rows = []
    for stamp, scope, event in reversed(group):
        reason = quality.negative(event)
        step = event.get("criterion") if method else event.get("step")
        prior = failed.get(step)
        name = event["key"][1]
        if prior and step is not None:
            action = "换用" if prior != name else "重试"
        else:
            action = "采用推荐" if event.get("reuse") else "调用"
        if reason:
            failed[step] = name
        elif prior:
            failed.pop(step, None)
        state = _summary(stamp, scope, event, event["trace"], set())
        rows.append(
            {
                "action": action,
                "name": name,
                "result": state["status"],
                "failed": bool(reason),
                "criterion": state["criterion"],
                "delivered": bool(event.get("delivered")),
            }
        )
    return rows


def _outcome(entries):
    """同一经验每组最多计一次交付，执行成败与通过验收分开统计。"""
    traces = {}
    recovered = defaultdict(set)
    issue = ""
    proof = None
    for _, _, event, _, _ in entries:
        trace = event["trace"]
        # 同组末尾可能另有一次普通调用，不能覆盖已经交付的证据或推荐使用标记。
        verified, reused = traces.get(trace, (False, False))
        traces[trace] = (verified or quality.evidence(event) == "verified", reused or bool(event.get("reuse")))
        if proof is not None or issue:
            continue
        if quality.operation_recovered(event, recovered[trace, event.get("step"), tuple(event["key"])]):
            continue
        if reason := quality.negative(event):
            issue = reason
        elif quality.evidence(event) == "verified":
            proof = event
    return traces, issue, proof


def _card(entries, mode) -> dict:
    stamp, scope, _, lesson, items = entries[0]
    traces, issue, proof = _outcome(entries)
    verified = sum(ok for ok, _ in traces.values())
    reused = sum(used for _, used in traces.values())
    failures = sum(bool(quality.negative(e)) for _, _, e, _, _ in entries)
    status = "待修正" if issue else "已验证" if proof else "待验证"
    rules = list(dict.fromkeys(lessons.instruction(item) for item in items))
    if mode == "pause":
        effect = "已暂停。新调用仍会记录，历史经验不参与推荐。"
    elif issue == "mcp_unavailable":
        effect = "先确认应用就绪，保留状态检查工具的正常排序。"
    elif issue:
        effect = "最近有未解决的异常，先降权并提示修正。"
    elif mode == "prefer":
        effect = "目标相似时优先参考，仍需核验本次结果。"
    elif proof and (verified >= 2 or len(items) > 1):
        effect = "可在相似任务开始时主动提示这条经验。"
    elif proof:
        effect = "已提高检索权重，等待更多任务验证。"
    elif len(items) > 1:
        effect = "可作为候选组合，尚未验证整条流程。"
    else:
        effect = "仅作为检索线索，尚未确认任务完成。"
    return dict(
        effect=effect,
        id=lesson,
        title=" → ".join(lessons.title(scope, item) for item in items),
        tools=[item["key"][1] for item in items],
        mode=mode,
        stage=status,
        advice=quality.REASONS[issue] if issue else "".join(rules[:2]),
        verified=verified,
        attempts=len(traces),
        reused=reused,
        failures=failures,
        calls=len(entries),
        success=sum(bool(e["ok"]) for _, _, e, _, _ in entries),
        date=time.strftime("%m-%d %H:%M", time.localtime(stamp)),
        scope=scope[:8],
    )


def _project(db, req, cutoff, excluded, page):
    view = req["view"]
    target = req.get("lesson")
    by_scope = defaultdict(list)
    for stamp, scope, sample in db.execute(
        "SELECT stamp,scope,sample FROM observations WHERE stamp>=? ORDER BY id DESC LIMIT ?", (cutoff, learning._LIMIT)
    ):
        event = orjson.loads(sample)
        if not event.get("trace") or not event.get("key"):
            continue
        by_scope[scope].append((stamp, event))
    settings = lessons.modes(db)
    all_rows = []
    show_methods = req.get("methods") is True
    task_groups = {}
    task_traces = set()
    for scope, rows in by_scope.items():
        if show_methods:
            hidden = set() if view == "records" else excluded
            for key, history in methods.groups(scope, rows, hidden).items():
                task_groups[key] = (scope, history)
                if key == target:
                    task_traces.update(trace for _, item in history for trace in item["traces"])
        routes = lessons.paths(scope, [ev for _, ev in rows])
        for (stamp, event), (lesson, items) in zip(rows, routes):
            all_rows.append((stamp, scope, event, lesson, items))
    all_rows.sort(key=lambda row: row[0], reverse=True)
    by_lesson = defaultdict(list)
    by_trace = defaultdict(list)
    for row in all_rows:
        stamp, scope, event, lesson, items = row
        if event["trace"] not in excluded and (
            event["trace"] in task_traces or not learning.is_auxiliary(scope, event)
        ):
            by_lesson[lesson].append(row)
            by_trace[event["trace"]].append((stamp, scope, event))
    if "mode" in req:
        if (
            view != "results"
            or target not in (task_groups if show_methods else by_lesson)
            or req["mode"] not in ("auto", "prefer", "pause")
        ):
            return {"error": "经验已变化，请刷新后重试"}
        scope = task_groups[target][0] if show_methods else by_lesson[target][0][1]
        lessons.set_mode(db, scope, target, req["mode"])
        settings[target] = req["mode"]
    counts = {"已验证": 0, "待验证": 0, "待修正": 0}
    if view == "results":
        groups = []
        if show_methods:
            cards = [
                methods.card(scope, key, history, settings.get(key, "auto"))
                for key, (scope, history) in task_groups.items()
            ]
            cards.sort(key=lambda c: task_groups[c["id"]][1][0][0], reverse=True)
        else:
            cards = [_card(entries, settings.get(key, "auto")) for key, entries in by_lesson.items()]
        for card in cards:
            counts[card["stage"]] += 1
            if not req.get("stage") or req["stage"] == card["stage"]:
                groups.append(card)
    else:
        relevant = {
            event["trace"]
            for _, scope, event, key, _ in all_rows
            if (
                not target
                or event["trace"] in task_traces
                or (key == target and not learning.is_auxiliary(scope, event))
            )
            and (not req.get("group") or event["trace"] == req["group"])
        }
        if view == "process":
            groups = [trace for trace in by_trace if trace in relevant]
        else:
            groups = [row for row in all_rows if row[2]["trace"] in relevant]
    total = len(groups)
    page = min(page, max(1, (total + _PAGE_SIZE - 1) // _PAGE_SIZE))
    rows = []
    for key in groups[(page - 1) * _PAGE_SIZE : page * _PAGE_SIZE]:
        if view == "results":
            rows.append(key)
        elif view == "process":
            path = by_trace[key]
            stamp, scope, event = path[0]
            rows.append(
                dict(
                    time=time.strftime("%m-%d %H:%M", time.localtime(stamp)),
                    title=lessons.title(scope, event),
                    steps=_timeline(path, show_methods),
                    trace=key,
                )
            )
        else:
            stamp, scope, event, _, _ = key
            rows.append(_summary(stamp, scope, event, event["trace"], excluded))
    result = {"rows": rows, "page": page, "more": page * _PAGE_SIZE < total, "total": total}
    if view == "results":
        result["counts"] = counts
    return result


def records(raw: str) -> dict:
    """仅由能力管理页面主动打开。列表和写入响应都不返回任务特征或对话。"""
    try:
        req = orjson.loads(raw)
        if not isinstance(req, dict):
            return {"error": "无效请求"}
        if req.get("view", "records") not in ("results", "process", "records") or (
            "mode" in req and ("trace" in req or req.get("view") != "results")
        ):
            return {"error": "无效操作"}
        page = req.get("page", 1)
        if type(page) is not int or not 1 <= page <= learning._LIMIT:
            return {"error": "无效页码"}
        path = learning._db_path()
        if not path.is_file():
            return {"rows": [], "page": 1, "total": 0}
        now = time.time()
        cutoff = now - 30 * learning._DAY
        with closing(sqlite3.connect(path, timeout=0.1)) as db, db:
            if "trace" in req:
                trace = req["trace"]
                if (
                    not isinstance(trace, str)
                    or not re.fullmatch("[a-f0-9]{32}", trace)
                    or type(req.get("exclude")) is not bool
                ):
                    return {"error": "无效操作"}
                db.execute("BEGIN IMMEDIATE")
                if not db.execute(
                    "SELECT 1 FROM observations WHERE stamp>=? AND json_extract(CAST(sample AS TEXT),'$.trace')=? LIMIT 1",
                    (cutoff, trace),
                ).fetchone():
                    return {"error": "记录已过期，请刷新"}
                db.execute("CREATE TABLE IF NOT EXISTS excluded_traces (trace TEXT PRIMARY KEY,stamp REAL NOT NULL)")
                db.execute("DELETE FROM excluded_traces WHERE stamp<? OR trace=?", (cutoff, trace))
                if req["exclude"]:
                    db.execute("INSERT INTO excluded_traces VALUES(?,?)", (trace, now))
            if "mode" in req:
                db.execute("BEGIN IMMEDIATE")
            excluded = learning.excluded_traces(db)
            if req.get("view") in ("results", "process") or req.get("lesson") or req.get("group"):
                return _project(db, req, cutoff, excluded, page)
            total = db.execute("SELECT COUNT(*) FROM observations WHERE stamp>=?", (cutoff,)).fetchone()[0]
            page = min(page, max(1, (total + _PAGE_SIZE - 1) // _PAGE_SIZE))
            rows = []
            for stamp, scope, sample in db.execute(
                "SELECT stamp,scope,sample FROM observations WHERE stamp>=? ORDER BY id DESC LIMIT ? OFFSET ?",
                (cutoff, _PAGE_SIZE, (page - 1) * _PAGE_SIZE),
            ):
                event = orjson.loads(sample)
                rows.append(_summary(stamp, scope, event, event.get("trace", ""), excluded))
            return {"rows": rows, "page": page, "more": page * _PAGE_SIZE < total, "total": total}
    except sqlite3.Error, ValueError, TypeError, KeyError, IndexError:
        return {"error": "学习记录暂时不可用，请稍后刷新"}
