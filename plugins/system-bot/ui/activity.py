"""主对话下的独立活动。一次交付对应一个 run，连续追问共用一个 activity。"""

import json
import re
from itertools import islice

from .memory import _terms
from .presets import READ, WEB
from .store import line, lines, now, uid

ASSISTANT = (
    "你是用户的日常助手，负责把这件事从需求做到可核验的交付。直接用当前可用的工具处理，"
    "不要求用户建群、选择成员、配置流程、切换会话或代做你能做的步骤。"
    "必要时说明正在做什么，遇到真实阻塞只询问缺少的关键信息。"
    "后续消息是同一活动的补充，以最新要求为准，保留已经完成的工作。"
    "交付本地文件时请提供 Markdown 文件链接，正文只列结果和确实需要用户决定的事项。"
    "仅在系统有真实回执时才可声称创建了定时任务，否则提示用户使用输入框左侧的加号设置时间。"
)
AUTO_PLAN = (
    "日常对话、简单任务和需要你亲自修改的工作直接用自然语言回复，无须输出计划或 JSON。"
    "复杂任务可交给助手独立取证和复核，避免重复执行操作。只有需要分工或报告活动状态时才返回以下 JSON 对象。"
    "reply 面向用户，title 是简短活动标题，needsInput 仅在确实等待用户处理时为 true。"
    "每位助手只分派一次，确需使用其他人结果时把上游成员 ID 加入 dependsOn，不得形成循环。"
    '{"reply":"答复或分工说明","title":"活动标题","needsInput":false,'
    '"assignments":[{"botId":"成员ID","task":"具体任务","dependsOn":[]}]}。'
    "等待用户时 assignments 为空。助手清单如下。"
)

MAX_ACTIVE = 4
ACTIVE = ("running", "queued")
_NEW = re.compile(r"^(?:另一个|另一件|另起|新任务|换个(?:话题|任务)|还有一件|new (?:topic|task)\b)", re.I)
_ADDITIONAL = re.compile(r"^(?:另外|再帮我|顺便|同时|还有个|also\b|separately\b)", re.I)
_FOLLOW = re.compile(
    r"^(?:请|帮我|那|你)?(?:继续|接着|还是|再(?:看|试|查|做|跑|测|补|改|写|来|发)|刚才|刚刚|之前|上面|"
    r"上次|前面|这个|那个|这[些份次里个]|它|把它|改[成为]|补充|更正|还有呢|然后呢|进度|怎么[样了]|"
    r"好了[吗么]|实际测试|验证一下|先别|先不|等等|等一下|不对|不是|就按|就这样|按你|按上|用上|"
    r"都[要行可能]|[选用按]第?[一二三四五六七八九十1-9]|前者|后者|[换做]成|加上|去掉|先做|照着|"
    r"你刚|你说|你的|你还|有没有|要像|不[是行太]|效果|所有.*都|现在的|原来的|我说的|先前的|为什么[？?呢呀]?$|详细说|"
    r"有点|太.{1,8}了|还需|再加|帮我把它|别动|保留原|按照|按刚才|改为|还要|改一下|为什么这样|"
    r"continue\b|go on\b|keep going\b|what about\b|instead\b|try again\b|can you (?:make it|continue)\b)",
    re.I,
)
_REPLY = re.compile(
    r"^(?:好[的吧]?|可以|行|确认|同意|是的?|对[的]?|没问题|不[用了要]?|要|ok(?:ay)?|yes|no)[。.!！?？\s]*$", re.I
)
_COMMON = set(
    "帮我 帮忙 看看 检查 分析 现在 需要 整理 一下 可以 怎么 生成 进行 给我 方案 一个 这个 请你 直接 "
    "修改 一样 使用 另外 帮助 打开 创建 任务 所有 目前 文件 上的 效果 能够 可以 什么 我的 更新 今天 这个 "
    "the and for this that want need you your with into have please check help make write what how".split()
)


def title(text, files=()):
    if files and text.strip() in ("", "请查看附件。"):
        return files[0].get("name") or "附件"
    value = next((s.strip() for s in text.splitlines() if s.strip()), "对话")
    return re.sub(r"^(?:请)?(?:帮我|麻烦你|请你)\s*", "", value)[:60] or value[:60]


def associate_legacy(target, jobs):
    """已有私聊按原任务边界接入。保留消息、引用和旧任务 ID；没有任务的散行原样展示。"""
    owners = {
        job["userId"]: job
        for job in jobs
        if job.get("targetId") == target["id"] and job.get("id") and job.get("userId")
    }
    legacy = None
    for row in lines(target):
        if row.get("who") == "User":
            legacy = owners.get(row["id"])
            if legacy and not legacy.get("activityId"):
                legacy["activityId"] = legacy.get("scheduleId") or legacy["id"]
                legacy["activityTitle"] = title(legacy.get("task") or row["text"], row.get("attachments"))
            else:
                legacy = None
        if legacy and not row.get("runId"):
            row.update(runId=legacy["id"], activityId=legacy["activityId"])


def metadata(raw):
    """只把独立且完整的分派对象当作控制信息。普通 JSON、代码示例和正文不触发助手。"""
    text = raw.strip()
    if not text.startswith("{") or '"assignments"' not in text:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if isinstance(data, dict) and isinstance(data.get("reply"), str) and isinstance(data.get("assignments"), list):
        return data
    return None


def latest_jobs(jobs, target_id):
    seen = set()
    for job in reversed(jobs):
        key = job.get("activityId") or job.get("id")
        if job.get("targetId") == target_id and key and key not in seen:
            seen.add(key)
            yield job


def _overlap(words, text):
    return sum(3 if term.isascii() and len(term) >= 3 else 1 for term in words & _terms(text))


def _from_replies(recent, rows, words, query):
    """用户常沿用答复里的专名或直接选一个选项。只看近期面向用户的答复，不索引工具原文。"""
    candidates = {run["id"]: run for runs in recent.values() for run in runs}
    best, high = None, 1
    for row in islice(reversed(rows), 96):
        if row.get("who") in ("User", "System") or row.get("temporary") or row.get("aside"):
            continue
        run = candidates.pop(row.get("runId"), None)
        if not run:
            continue
        reply = row.get("text", "").strip()
        waiting = run is recent[run["activityId"]][0] and (run.get("needsInput") or reply.endswith(("？", "?")))
        if waiting and len(query) <= 16 and (words & _terms(reply[-180:]) or _REPLY.match(query)):
            return run
        score = _overlap(words, reply[:480] + " " + reply[-180:])
        if score > high:
            best, high = run, score
    return best


def related(jobs, text, requested="", rows=()):
    """明确打开的活动优先。只在本人的对话内查找，不读取别的 Bot 或群的消息。"""
    if requested:
        match = next((j for j in reversed(jobs) if j.get("activityId") == requested), None)
        if not match:
            raise ValueError("原活动已不存在，请回到主对话后发送。")
        return match
    query = text.strip()
    if not query or _NEW.search(query):
        return None
    recent = {}
    for job in reversed(jobs):
        key = job.get("activityId")
        if not key or job.get("scheduleId") or job.get("unstarted"):
            continue
        if key not in recent:
            if len(recent) >= 24:
                break
            recent[key] = []
        if len(recent[key]) < 3:
            recent[key].append(job)
    if not recent:
        return None
    latest = next(iter(recent.values()))[0]
    words = _terms(query[:512]) - _COMMON
    best, high = None, 0
    for runs in recent.values():
        topic = " ".join([runs[0].get("activityTitle", ""), *(j.get("task", "")[:400] for j in runs)])
        score = _overlap(words, topic)
        if score >= 2 and score > high:
            best, high = runs[0], score
    if best or _ADDITIONAL.search(query):
        return best
    if prior := _from_replies(recent, rows, words, query):
        return prior
    if _FOLLOW.search(query) or _REPLY.match(query):
        return latest
    if latest.get("needsInput") and not re.match(
        r"^(?:请|帮我|查|做|写|整理|分析|设计|创建|准备|翻译|生成|打开)", query
    ):
        return latest
    if len(query) <= 48 and words & _terms(latest.get("task", "")[:400]) and len(words) < 14:
        return latest
    return None


def submission(target, jobs, text, files, refs, client, no_tools, requested):
    key = target["id"]
    if not requested and refs:
        # 引用的是同一位助手的消息时，用引用定位原活动；跨会话引用只发送选中的摘要。
        quoted = {r.get("lineId") for r in refs if r.get("id") == key}
        topics = {r["activityId"] for r in lines(target) if r["id"] in quoted and r.get("activityId")}
        if len(topics) == 1:
            requested = topics.pop()
    prior = related([j for j in jobs if j.get("targetId") == key], text, requested, lines(target))
    run = uid()
    activity = prior["activityId"] if prior else run
    user = line(
        "User",
        text.strip(),
        attachments=files or [],
        references=refs or [],
        clientMessageId=client,
        runId=run,
        activityId=activity,
    )
    if client:
        user["id"] = client
    job = dict(
        id=run,
        targetId=key,
        botId=key,
        roomId=None,
        persisted=True,
        at=now(),
        status="queued",
        task=text,
        userId=user["id"],
        toolCalls=0,
        scheduleId="",
        activityId=activity,
        activityTitle=(prior.get("activityTitle") if prior else None) or title(text, files),
    )
    if no_tools:
        user["noTools"] = job["noTools"] = True
    return job, user


def history(target, job, jobs, *, before_user=""):
    """排队的用户消息可能比上一次交付更早写入，按执行次序交给模型。"""
    key = job["activityId"]
    order = {}
    for previous in jobs:
        if before_user and previous.get("userId") == before_user:
            break
        if (
            previous.get("activityId") == key
            and previous.get("targetId") == target["id"]
            and previous["status"] == "completed"
            and not previous.get("scheduleCreated")
        ):
            order[previous["id"]] = len(order)
    rows = [r for r in lines(target) if r.get("runId") in order and not r.get("temporary")]
    rows.sort(key=lambda r: order[r["runId"]])
    return rows


def helpers(lead):
    """临时助手只使用主模型和主对话已允许的只读能力，不创建成员或长期会话。"""
    for key, name, task, allowed in (
        ("research", "资料检索", "查找原始资料，给出来源、时间和证据缺口。", WEB),
        ("inspect", "文件分析", "只读核对文件和项目，给出可复查的位置与事实。", READ),
        ("review", "独立复核", "独立检验结论和边界情况，标注证据不足之处。", READ + WEB),
    ):
        enabled = lead.get("hostTools")
        yield dict(
            id=f"helper-{key}-{lead['id']}",
            name=name,
            roleLabel=task,
            instructions=task,
            agentMode="agent",
            temporary=True,
            workDir=lead.get("workDir", ""),
            defaultWorkspace=lead.get("defaultWorkspace"),
            modelKey=lead.get("modelKey", ""),
            hostTools=[n for n in allowed if enabled is None or n in enabled],
        )
