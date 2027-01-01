"""主助手的对话记录。活动管理的是工作，主对话按用户可见的先后顺序承接。"""

from . import activity
from .store import lines

# 控制随请求携带的近期正文量。始终保留紧邻的一整轮，最终模型预算仍由上下文管线决定。
RECENT_TURNS = 8
RECENT_CHARS = 16000


def _recent(target, jobs, before):
    """以用户发出消息时的记录为界。排队期间更晚发起的任务即使先完成也不会插进来。"""
    key = target["id"]
    ordered = {}
    for job in jobs:
        if job.get("userId") == before:
            break
        if (
            job.get("targetId") == key
            and job.get("status") == "completed"
            and not job.get("scheduleId")
            and not job.get("scheduleCreated")
            and not job.get("unstarted")
        ):
            ordered[job["id"]] = job
    pairs = {}
    for row in lines(target):
        rid = row.get("runId")
        if rid not in ordered or row.get("aside") or row.get("temporary") or row.get("delegated"):
            continue
        if row.get("who") == "User" or (row.get("botId") == key and row.get("who") != "System" and row.get("text")):
            pairs.setdefault(rid, []).append(row)
    recent = []
    left = RECENT_CHARS
    for rid in reversed(ordered):
        rows = pairs.get(rid, [])
        if len(rows) < 2 or rows[0].get("who") != "User" or rows[-1].get("botId") != key:
            continue
        size = sum(len(r["text"]) for r in rows)
        if recent and size > left:
            break
        recent.append(rows)
        left -= size
        if ordered[rid].get("dialogueScope") or len(recent) >= RECENT_TURNS:
            break
    return [r for pair in reversed(recent) for r in pair]


def _with_answers(rows, target, questions):
    """保留主助手当时问了什么以及用户如何作答，跳过表单、未答和成员私下的提问。"""
    if not questions:
        return rows
    key = target["id"]
    answered = {}
    for card in questions:
        if (
            card.get("targetId") == key == card.get("botId")
            and card.get("runId")
            and card.get("status") == "answered"
            and card.get("text")
            and card.get("answer")
            and not card.get("roomId")
        ):
            answered.setdefault(card["runId"], []).append(card)
    result = []
    for row in rows:
        result.append(row)
        if row.get("who") == "User":
            for card in answered.get(row.get("runId"), ()):
                result.append(dict(who=target["name"], botId=key, text=card["text"]))
                result.append(dict(who="User", text=card["answer"]))
    return result


def history(target, job, jobs, user, questions):
    """用户明确选了范围时遵守该范围。普通主对话永远不靠活动分类才能看到上一轮。"""
    scope = job.get("dialogueScope")
    if scope == "fresh":
        return []
    before = user["id"]
    refs = user.get("references") or []
    if not scope and any(ref.get("excerptOnly") for ref in refs):
        return []
    if scope == "activity" or refs or user.get("attachments"):
        rows = activity.history(target, job, jobs, before_user=before, refs=refs)
    else:
        recent = _recent(target, jobs, before)
        # 只从原活动恢复材料；对话的其他部分只用双方在主窗口看到的文字。
        rows = [
            r if r.get("activityId") == job.get("activityId")
            else {k: r[k] for k in ("id", "who", "botId", "text", "runId") if k in r}
            for r in recent
        ]
    return _with_answers(rows, target, questions)
