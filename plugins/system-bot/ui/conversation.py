"""主助手的对话记录。活动管理的是工作，主对话按用户可见的先后顺序承接。"""

from . import activity, recall, tool_reply
from .store import lines

# 控制随请求携带的近期正文量。始终保留紧邻的一整轮，最终模型预算仍由上下文管线决定。
RECENT_TURNS = 8
RECENT_CHARS = 16000


def _recent(target, jobs, before, job):
    """以用户发出消息时的记录为界。排队期间更晚发起的任务即使先完成也不会插进来。"""
    key = target["id"]
    topic, query = job.get("activityId"), job.get("task", "")
    ordered = {}
    for entry in jobs:
        if entry.get("userId") == before:
            break
        if (
            entry.get("targetId") == key
            and entry.get("status") == "completed"
            and not entry.get("scheduleId")
            and not entry.get("scheduleCreated")
            and not entry.get("unstarted")
        ):
            ordered[entry["id"]] = entry
    pairs = {}
    failed = set()
    for row in lines(target):
        rid = row.get("runId")
        if rid not in ordered or row.get("aside") or row.get("temporary") or row.get("delegated"):
            continue
        if tool_reply.unavailable(row):
            failed.add(rid)
            continue
        if row.get("who") == "User" or (row.get("botId") == key and row.get("who") != "System" and row.get("text")):
            pairs.setdefault(rid, []).append(row)
    for rid in failed:
        pairs.pop(rid, None)
    recent = []
    left = RECENT_CHARS
    for rid in reversed(ordered):
        rows = pairs.get(rid, [])
        if len(rows) < 2 or rows[0].get("who") != "User" or rows[-1].get("botId") != key:
            continue
        # 独立材料开启的对话在已经换题后不继续上溯；紧邻问答仍保留可见正文。
        if recent and rows[0].get("attachments") and rows[0].get("activityId") != topic:
            break
        size = sum(len(r["text"]) for r in rows)
        if recent and size > left:
            break
        recent.append(rows)
        left -= size
        if ordered[rid].get("dialogueScope") or len(recent) >= RECENT_TURNS:
            break
    # 点名某个旧事项时，即使没有说“上次”，也可以补回那一轮。优先保留紧邻的完整问答。
    if topic != job.get("id") and len(ordered) > len(recent):
        seen = {pair[0]["runId"] for pair in recent}
        earlier = [
            rid
            for rid, prior in ordered.items()
            if prior.get("activityId") == topic and rid not in seen and rid in pairs
        ]
        if earlier:
            extra = recall.named_pairs(earlier, pairs, query, activity.COMMON_TERMS)
            recovered = []
            for rid in extra:
                rows = pairs[rid]
                if len(rows) < 2 or rows[0].get("who") != "User" or rows[-1].get("botId") != key:
                    continue
                size = sum(len(r["text"]) for r in rows)
                room = len(recent) + len(recovered) < RECENT_TURNS
                available = left if room else left + sum(len(r["text"]) for r in recent[-1])
                if size > available:
                    continue
                if not room:
                    recent.pop()
                recovered.append(rows)
                left = available - size
            recent.extend(recovered)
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
                question = card["text"]
                if choices := card.get("choices"):
                    question += "\n" + "\n".join(f"{chr(65 + i)}. {choice}" for i, choice in enumerate(choices))
                result.append(dict(who=target["name"], botId=key, text=question))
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
    reply = user.get("replyTo")
    if reply:
        refs = [*refs, dict(id=target["id"], lineId=reply)]
    if scope == "activity" or refs or user.get("attachments"):
        rows = activity.history(target, job, jobs, before_user=before, refs=refs)
        if reply:
            # 对原条目做临时标注。长对话保留它所在的完整一轮，不在用户正文里重复拼接原文。
            if not any(row.get("id") == reply for row in rows):
                raise ValueError("原消息已无法读取，请重新选择。")
            rows = [
                dict(row, text="〔本次回复指向的原消息，仅供参考〕\n" + row["text"]) if row.get("id") == reply else row
                for row in rows
            ]
    else:
        recent = _recent(target, jobs, before, job)
        # 只从原活动恢复材料；对话的其他部分只用双方在主窗口看到的文字。
        rows = [
            r
            if r.get("activityId") == job.get("activityId")
            else {k: r[k] for k in ("id", "who", "botId", "text", "runId") if k in r}
            for r in recent
        ]
    return _with_answers(rows, target, questions)
