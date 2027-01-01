"""规划和交接。只用本轮可用成员，工作线程不持有可写的会话数据。"""

import json
import re
from queue import Empty, SimpleQueue
from threading import Thread

from .store import line

PLAN = (
    "简单问题直接解决。需要分工时，按成员特长给出具体任务、交付物与核验方式，避免重复执行同一操作。"
    "可并行的任务不设依赖。只有确实要用另一人的结果时，才在 dependsOn 中填写该成员的 ID，例如先统计再复核。"
    "每人最多一次，只能依赖本次分派的其他成员，禁止循环。reply 向用户简述分工，不能把计划说成结果。"
    '最终只输出 JSON：{"reply":"答复","assignments":[{"botId":"成员ID","task":"具体任务","dependsOn":[]}]}。'
    "不分派时 assignments 为空。可分派成员如下。"
)
SUMMARY = (
    "面向用户交付最终结果。只使用成员实际交回的材料，保留关键数据、文件位置和来源。"
    "指出结论冲突、未验证事项和未完成步骤。不要把建议或计划说成已执行，不再分派。"
)


def direct_members(target, members, prompt):
    """记录直接回答的成员，恢复时不再对旧消息重新匹配 @ 名称。"""
    if "members" in target and prompt.split(maxsplit=1)[:1] == ["/team"]:
        return []
    pattern = "|".join(re.escape(n) for n in sorted((b["name"] for b in members), key=len, reverse=True))
    mentions = set(re.findall(r"@(" + pattern + r"|all|所有人|全体成员)(?=$|[\s,，、。！？:：])", prompt))
    all_members = bool(mentions & {"all", "所有人", "全体成员"})
    selected = [b["id"] for b in members if all_members or b["name"] in mentions]
    if not selected and target.get("replyMode") == "everyone":
        return [b["id"] for b in members]
    return selected


def plan_from(text, workers):
    try:
        obj, _ = json.JSONDecoder().raw_decode(text[text.index("{") :])
    except ValueError:
        if '"assignments"' in text and "{" in text:
            raise ValueError("管理员返回的分工格式不完整，未派发任务。") from None
        return text, []
    if not isinstance(obj, dict) or not isinstance(obj.get("reply"), str):
        if isinstance(obj, dict) and "assignments" in obj:
            raise ValueError("管理员未返回有效的分工说明，未派发任务。")
        return text, []
    assignments = obj.get("assignments", [])
    if not isinstance(assignments, list):
        raise ValueError("管理员返回的分工列表无效，未派发任务。")
    by_id = {b["id"]: b for b in workers}
    steps = []
    for row in assignments:
        if not isinstance(row, dict):
            continue
        key, task, deps = row.get("botId"), row.get("task"), row.get("dependsOn", [])
        if not isinstance(key, str) or key not in by_id or not isinstance(task, str) or not task.strip():
            continue
        if not isinstance(deps, list) or not all(isinstance(d, str) for d in deps):
            raise ValueError("管理员返回的任务依赖无效，未派发任务。")
        steps.append(
            dict(
                botId=key,
                name=by_id.pop(key)["name"],
                task=task.strip(),
                dependsOn=list(dict.fromkeys(deps)),
                status="queued",
            )
        )
    if assignments and not steps:
        raise ValueError("没有匹配到可执行任务的成员，请核对分工。")
    return obj["reply"].strip(), steps


def execute_steps(turn, history, steps, plan_id=None):
    """有空位就启动已就绪的任务，不等整批结束。只有串行模式共享全部已交回结果。"""
    members = {b["id"]: b for b in turn.members}
    serial = turn.target.get("executionMode") == "serial"
    limit = 1 if serial else 4
    outputs = dict(turn.resume["outputs"]) if turn.resume else {}
    pending = {s["botId"]: s for s in steps if s["botId"] not in outputs}
    running = {}
    failures = {}
    results = SimpleQueue()

    def publish():
        if plan_id:
            turn.send("assignments", plan_id, [dict(s) for s in steps])

    def work(key, context):
        try:
            turn.token.check()
            text, rid = turn.complete(members[key], context)
            results.put((key, text, rid, None))
        except Exception as exc:
            results.put((key, "", "", exc))

    while pending or running:
        turn.token.check()
        for key, step in list(pending.items()):
            if len(running) >= limit:
                break
            deps = step["dependsOn"]
            if not all(d in outputs for d in deps):
                continue
            if turn.job.get("messageBody"):
                # 传话不向下一位成员附送其他人的答复。
                context = list(history)
            elif serial and not plan_id:
                # 串行直接回复续做时，不把排在后面的已完成答案提前交给前一位成员。
                prior = []
                for item in steps:
                    if item["botId"] == key:
                        break
                    if item["botId"] in outputs:
                        prior.append(outputs[item["botId"]])
                context = [*history, *prior]
            else:
                context = [*history, *(outputs.values() if serial else (outputs[d] for d in deps))]
            if step["task"]:
                context.append(line("User", "管理员分派的任务（以用户原始要求为准）：" + step["task"]))
            step["status"] = "running"
            running[key] = pending.pop(key)
            if limit == 1 or len(steps) == 1:
                publish()
                work(key, context)
            else:
                Thread(target=work, args=(key, context), daemon=True, name="bot-member-" + key[:8]).start()
        if not running:
            # 未知依赖、环或上游失败都不能降级成无依赖执行。
            for key, step in pending.items():
                missing = [
                    members[d]["name"] if d in members else "未知成员" for d in step["dependsOn"] if d not in outputs
                ]
                reason = "未收到上游结果：" + "、".join(missing)
                step.update(status="blocked", error=reason)
                failures[key] = reason
            break
        if limit > 1 and len(steps) > 1:
            publish()
        while True:
            turn.token.check()
            try:
                key, text, rid, error = results.get(timeout=0.2)
                break
            except Empty:
                continue
        turn.token.check()
        step = running.pop(key)
        if error:
            failures[key] = turn.error(error)
            step.update(status="failed", error=failures[key])
        else:
            outputs[key] = line(members[key]["name"], text, botId=key)
            step.update(status="completed", resultId=rid)
    publish()
    return list(outputs.values()), [members[k]["name"] + " · " + reason for k, reason in failures.items()]
