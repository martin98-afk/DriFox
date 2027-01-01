"""按原始消息边界读取执行记录。继续分工时只复用本会话中已交回的正文。"""

from graphlib import CycleError, TopologicalSorter

from .store import lines

ISSUES = {"interrupted", "error", "stopped", "failed"}
LABELS = {
    "running": "运行中",
    "completed": "回合已结束，结果尚未独立核验",
    "stopped": "已停止",
    "interrupted": "意外中断",
    "error": "执行出错",
    "failed": "执行失败",
    "cancelled": "已取消",
}


def blocked(job):
    """普通澄清问题只需在原地答复。发生明确的文件读写失败才允许核对后重试。"""
    return job.get("status") == "completed" and bool(job.get("needsInput") and job.get("attention"))


def segment(target, job):
    log = lines(target)
    start = next((i for i, row in enumerate(log) if row["id"] == job.get("userId") and row["who"] == "User"), None)
    if start is None:
        raise ValueError("已找不到原始消息，不能自动恢复。")
    if job.get("activityId"):
        return start, log[start], [r for r in log[start + 1 :] if r.get("runId") == job["id"]]
    end = next((i for i in range(start + 1, len(log)) if log[i]["who"] == "User"), len(log))
    return start, log[start], log[start + 1 : end]


def receipt(job, rows, user) -> dict:
    events: list[dict] = [dict(at=job["at"], status="running", label="提交任务")]
    tools = {}
    results = []
    calls = 0
    for row in rows:
        if row["who"] == "System":
            continue
        if row["text"]:
            results.append(f"{row['who']} · {row['text']}")
        if row.get("at"):
            kind = {"plan": "规划", "resume": "恢复分工", "summary": "汇总"}.get(row.get("kind"), "回复")
            events.append(dict(at=row["at"], label=row["who"] + " · 开始" + kind))
        for tool in row.get("toolEvents") or []:
            calls += 1
            name, status = tool["name"], tool["status"]
            stats = tools.setdefault(name, dict(name=name, calls=0, failures=0, cancelled=0))
            stats["calls"] += 1
            stats["failures"] += status == "failed"
            stats["cancelled"] += status == "cancelled"
            if tool.get("at"):
                events.append(
                    dict(
                        at=tool["at"],
                        label=row["who"]
                        + " · "
                        + name
                        + " · "
                        + ("已返回" if status == "completed" else LABELS.get(status, status)),
                    )
                )
    status = job["status"]
    if job.get("endedAt"):
        events.append(dict(at=job["endedAt"], status=status, label=LABELS.get(status, status)))
    events.sort(key=lambda e: e["at"])
    total = max(job.get("toolCalls") or 0, calls)
    verified = job["attention"] if blocked(job) else LABELS.get(status) or str(status)
    note = verified
    if total:
        note += f"。已记录 {total} 次工具请求"
        if total > calls:
            note += f"，保留 {calls} 条明细"
        note += "。恢复前请检查文件和外部操作，避免重复执行。"
    return dict(
        events=events,
        note=note,
        verification=verified,
        tools=list(tools.values()),
        toolCalls=total,
        files=f"原消息附件 {len(user.get('attachments') or [])} 个",
        evidenceLimited=total > calls,
        observedEvents=len(events),
        canRetry=(status in ISSUES or blocked(job)) and not job.get("dismissed"),
        result="\n".join(results)[-12000:],
    )


def resume_plan(target, rows, members, job):
    root = job.get("rootUserId", job["userId"])
    direct = job.get("directIds")
    plan = next((r for r in rows if r.get("assignments") and r.get("kind") in ("plan", "resume")), None)
    if not plan and not direct:
        return None
    ids = {b["id"]: b["name"] for b in members}
    # 多次恢复时，交付物可能来自更早的同一任务。不能复用之后无关对话的结果。
    source = next((i for i, r in enumerate(lines(target)) if r["id"] == root), None)
    if source is None:
        raise ValueError("找不到原分工，无法续做。")
    results = {}
    in_task = False
    runs = set()
    for row in lines(target)[source:]:
        if row["who"] == "User":
            in_task = row["id"] == root or row.get("recoveryRootId") == root
            if in_task and row.get("runId"):
                runs.add(row["runId"])
        elif row.get("kind") == "reply" and "durationMs" in row:
            if row.get("runId") in runs if job.get("activityId") else in_task:
                results[row["id"]] = row
    graph, outputs, steps = {}, {}, []
    if direct:
        if len(set(direct)) != len(direct) or any(key not in ids for key in direct):
            raise ValueError("原回复成员已变更，请重新核对。")
        if job["directMode"] != target.get("executionMode", "parallel"):
            raise ValueError("群聊串并行设置已变更，请重新核对。")
        for key in direct:
            steps.append(dict(botId=key, name=ids[key]))
            if rid := job["directResults"].get(key):
                row = results.get(rid)
                if not row or row.get("botId") != key or not row["text"].strip():
                    raise ValueError("已完成的成员回复缺失，不能自动续做。")
                outputs[key] = row
        return dict(direct=True, steps=steps, outputs=outputs)
    lead = target.get("adminId") or target["id"]
    if not plan or plan.get("botId") != lead or lead not in ids:
        raise ValueError("管理员已变更，请检查后重新规划。")
    for step in plan["assignments"]:
        key, deps = step["botId"], step["dependsOn"]
        if key == lead or key not in ids or key in graph:
            raise ValueError("参与分工的成员已变更，请检查后重新规划。")
        graph[key] = deps
        new: dict = dict(botId=key, name=step["name"], task=step["task"], dependsOn=deps, status="queued")
        if step["status"] == "completed":
            row = results.get(step.get("resultId"))
            if not row or row.get("botId") != key or not row["text"]:
                raise ValueError("原交付结果缺失，请检查后重新规划。")
            outputs[key] = row
            new.update(status="completed", resultId=row["id"], reused=True)
        steps.append(new)
    try:
        if any(d not in graph for deps in graph.values() for d in deps):
            raise ValueError("分工缺少上游成员，请重新规划。")
        TopologicalSorter(graph).prepare()
    except CycleError:
        raise ValueError("分工存在循环依赖，请重新规划。") from None
    return dict(steps=steps, outputs=outputs)
