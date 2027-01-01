"""把明确的时间和动作预填成原有的本机定时任务。识别本身不落盘。"""

import re
from datetime import datetime, timedelta

from .store import line, next_due, now, uid

_NUM = r"[0-9零〇一二两三四五六七八九十]{1,4}"
_DAYS = "一二三四五六日"
_OFFSET = re.compile(rf"(?P<repeat>每隔?|再过|过)?\s*(?P<n>{_NUM})\s*(?P<unit>分钟|小时|天)(?P<later>之后|以后|后)?")
_CLOCK = re.compile(
    rf"(?P<date>每天|每日|每个?工作日|每[周星]期?[一二三四五六日天]|今天|明天|后天|明早|明晚|\d{{4}}-\d{{1,2}}-\d{{1,2}})?"
    rf"\s*(?P<period>凌晨|早上|上午|中午|下午|傍晚|晚上)?\s*(?P<h>{_NUM})\s*"
    rf"(?:(?:点|时)(?:钟|(?P<half>半)|(?P<m>{_NUM})分?)?|[:：](?P<mm>\d{{2}}))"
)
_ACTIONS = re.compile(
    r"^(提醒我|通知我|叫我|帮我|替我|为我|请|检查|查看|整理|汇总|总结|复查|跟进|生成|更新|运行|执行|发送|推送|查询|复盘|核对|重复)"
)
_PREFIX = re.compile(
    r"^(?:请)?(?:帮我|给我|替我)?(?:设置|创建|新增)?(?:一个)?(?:定时任务|定时提醒|提醒)?[，,：:\s]*(?:在)?"
)
_DIGITS = "零一二三四五六七八九"


def _number(value):
    if value.isdecimal():
        return int(value)
    value = value.replace("两", "二").replace("〇", "零")
    if "十" in value:
        high, low = value.split("十", 1)
        if len(high) > 1 or len(low) > 1 or "十" in low:
            raise ValueError
        return _DIGITS.index(high or "一") * 10 + _DIGITS.index(low or "零")
    return int("".join(str(_DIGITS.index(x)) for x in value))


def _clock(match, start):
    day, period = match["date"] or "", match["period"] or ""
    if not day and not period:
        return None
    if day in {"明早", "明晚"}:
        day, period = "明天", "早上" if day == "明早" else "晚上"
    hour = _number(match["h"])
    minute = 30 if match["half"] else _number(match["m"] or match["mm"] or "0")
    if period in {"下午", "晚上", "傍晚"} and 1 <= hour <= 11:
        hour += 12
    if period == "中午" and 1 <= hour <= 3:
        hour += 12
    if period == "凌晨" and hour == 12:
        hour = 0
    if hour > 23 or minute > 59 or (period in {"上午", "早上"} and hour > 12):
        return None
    clock = f"{hour:02}:{minute:02}"
    if day in {"每天", "每日"}:
        return {"kind": "daily", "time": clock}, "每天 " + clock
    if day.endswith("工作日"):
        return {"kind": "weekly", "time": clock, "weekdays": [1, 2, 3, 4, 5]}, "周一至周五 " + clock
    if day.startswith("每"):
        weekday = _DAYS.index(day[-1].replace("天", "日")) + 1
        return {"kind": "weekly", "time": clock, "weekdays": [weekday]}, f"每周{_DAYS[weekday - 1]} {clock}"
    if "-" in day:
        year, month, date = map(int, day.split("-"))
        start = start.replace(year=year, month=month, day=date)
    else:
        start += timedelta(days={"明天": 1, "后天": 2}.get(day, 0))
    return _once(start.replace(hour=hour, minute=minute, second=0, microsecond=0))


def _once(when):
    if datetime.fromtimestamp(when.timestamp(), tz=when.tzinfo) != when:
        return None
    return {"kind": "at", "at": when.isoformat(timespec="seconds")}, when.strftime("%Y-%m-%d %H:%M")


def preview(text, start=None):
    """保留非调度消息的原意。用户看到明确的本地时间后自行确认，也可照常发消息。"""
    if len(text) > 4000:
        return None
    start = start or datetime.now()
    raw = _PREFIX.sub("", text.strip(), count=1)
    if not (match := _OFFSET.match(raw) or _CLOCK.match(raw)):
        return None
    action = raw[match.end() :].lstrip("，。,:： \n\t")
    if not _ACTIONS.match(action) or len(action) < 3 or action.endswith(("？", "?", "吗", "么")):
        return None
    try:
        if match.re is _OFFSET:
            repeat = (match["repeat"] or "").startswith("每")
            if repeat == bool(match["later"]):
                return None
            minutes = _number(match["n"]) * {"分钟": 1, "小时": 60, "天": 1440}[match["unit"]]
            if minutes < 1 or (repeat and minutes > 10080):
                return None
            spec = (
                ({"kind": "every", "minutes": minutes}, f"每隔 {minutes} 分钟")
                if repeat
                else _once(start + timedelta(minutes=minutes))
            )
        else:
            spec = _clock(match, start)
        if not spec:
            return None
        when, label = spec
        at = next_due(when, start)
        if at is None or at <= start.timestamp() * 1000:
            return None
    except ValueError, OverflowError, OSError:
        return None
    return {"title": action.splitlines()[0][:48], "prompt": action, "when": when, "label": label}


def record(target, task, text, label, parent):
    """调度创建回执单独标记，不计作模型运行或工具执行。"""
    key = parent.get("activityId") or task["id"]
    task["activityId"] = key
    task["activityTitle"] = parent.get("activityTitle") or task["title"]
    run = uid()
    user = line("User", text, activityId=key, runId=run)
    reply = line(
        target["name"],
        f"定时任务已创建。{label}，{task['prompt']}。结果会发到这里。",
        botId=target["id"],
        activityId=key,
        runId=run,
        scheduleCreated=task["id"],
    )
    target["chat"].extend((user, reply))
    return dict(
        id=run,
        activityId=key,
        activityTitle=task["activityTitle"],
        targetId=target["id"],
        botId=target["id"],
        userId=user["id"],
        task=text,
        at=now(),
        endedAt=now(),
        persisted=True,
        status="completed",
        scheduleId=task["id"],
        scheduleCreated=True,
        toolCalls=0,
    )
