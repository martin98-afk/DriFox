"""主对话向已有团队成员传话。只接受当前用户的明确收件人和消息，分派工作仍走规划器。"""

import re

from .store import lines

_PREFIX = r"(?:请\s*)?(?:帮我\s*)?(?:给|向|和|跟|对)\s*(?P<to>[^\n：:。？！!?]{1,256}?)\s*"
_GREETING = re.compile(_PREFIX + r"(?:打(?:一?个)?招呼|问(?:声|个)?好|说(?:声|句)?你好|致意)[。！!]*")
_MESSAGE = re.compile(_PREFIX + r"(?:发(?:一[条句]|个)?(?:消息|信息|问候)|说|转告)\s*[：:]\s*(?P<body>\S.*)", re.S)
_TEAM = re.compile(r"(?:所有|全部|其余|全体|其[他它])\s*的?\s*(?:智能体|助手|成员|机器人|bots?|agents?)", re.I)
_CONFIRM = re.compile(r"(?:全部|所有成员|都发|全发|都问候|全部都发)[。！!]*")


def _recipients(address, members):
    if _TEAM.fullmatch(address):
        return [b["id"] for b in members]
    # 完整匹配，避免 test 命中 test 副本。部分名称不明或重名时不投递。
    selected = []
    rest = address
    while rest:
        matches = [b for b in members if rest.startswith(b["name"]) and b["name"]]
        if not matches:
            return None
        longest = max(len(b["name"]) for b in matches)
        matches = [b for b in matches if len(b["name"]) == longest]
        if len(matches) != 1:
            return None
        selected.append(matches[0]["id"])
        rest = rest[longest:]
        if rest:
            sep = re.match(r"\s*(?:[、，,]|和|与|以及)\s*(?=\S)", rest)
            if not sep:
                return None
            rest = rest[sep.end() :]
    return list(dict.fromkeys(selected))


def _pending(target, jobs, topic, members):
    """兼容老版本发出的对象确认。用户必须刚明确要求传话，助手或引用中的文字不能发起投递。"""
    prev = next((j for j in reversed(jobs) if j["targetId"] == target["id"]), None)
    if (
        not prev
        or prev.get("activityId") != topic
        or prev.get("status") != "completed"
        or prev.get("scheduleId")
        or prev.get("directIds")
        or prev.get("toolCalls")
    ):
        return ""
    rows = [r for r in lines(target) if r.get("runId") == prev["id"]]
    if len(rows) != 2:
        return ""
    user, answer = rows
    if (
        user.get("who") != "User"
        or user.get("references")
        or user.get("attachments")
        or user.get("replyTo")
        or answer.get("botId") != target["id"]
        or answer.get("assignments")
    ):
        return ""
    body = answer["text"]
    if not (prev.get("needsInput") or re.search(r"(?:哪位|哪些|确认一下对象|谁)[^。]*[？?。]", body)):
        return ""
    # 问完后新加入的成员不能因为一次“全部”被顺带选中。
    if not all(b["name"] in body for b in members):
        return ""
    return user["text"].strip()


def bind(target, members, jobs, job, user):
    """在入队时固定收件人 ID，恢复或排队期间不根据名称重选。"""
    if user.get("attachments") or user.get("references") or user.get("replyTo"):
        return
    others = [b for b in members if b["id"] != target["id"] and not b.get("private") and not b.get("temporary")]
    text = user["text"]
    followup = _CONFIRM.fullmatch(text)
    if followup:
        text = _pending(target, jobs, job["activityId"], others)
    match = _GREETING.fullmatch(text) or _MESSAGE.fullmatch(text)
    if not match:
        return
    ids = _recipients(match["to"].strip(), others)
    if ids is None:
        return
    if not followup and job["topicSource"] == "automatic":
        job.update(activityId=job["id"], activityTitle=text[:60])
        user["activityId"] = job["id"]
    job.update(messageBody=match.groupdict().get("body", "你好！"), directIds=ids, noTools=True)


def receipt(job, replies):
    if not job["directIds"]:
        return "团队里还没有可联系的其他智能体。"
    received = {r["botId"]: r for r in replies}
    items = [received[key] for key in job["directIds"] if key in received]
    if not items:
        return ""
    return f"收到 {len(items)} 位成员的回复。\n\n" + "\n\n".join(f"- **{r['who']}**　{r['text']}" for r in items)
