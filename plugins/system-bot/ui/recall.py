"""在同一个 Bot 的原始对话中找回话题。不存副本，不向模型发送其他活动的候选内容。"""

import re
from collections import Counter

from .memory import _terms, preference

_RECALL = re.compile(
    r"还记得|记不记得|聊过|提过|说过|提到|回到|之前|先前|最早|最初|当时|前几天|前天|昨天|去年|"
    r"上(?:回|次|周|个?月|个?星期)|\b(?:remember|previously|earlier|last (?:week|time|month|year)|we discussed)\b",
    re.I,
)
_REFERENCE = re.compile(_RECALL.pattern + r"|原来|后来|那个|那场|那件|那份|那次|哪儿|叫什么|是什么|是多少", re.I)
_FIRST = re.compile(
    r"(?:(?:我们|咱们|我(?:跟你|和你|对你|给你)?)?(?:最开始|最早|最初|第一次)(?:问|说|聊)|"
    r"(?:我(?:发的|说的)?|对话的)第一(?:条消息|句话)|\bmy first (?:message|question)\b)",
    re.I,
)
_CORRECTION = re.compile(
    r"^(?:不对|不是|更正|纠正|说错|我改主意|最终决定|最后定|取消|改在|改成|改为|改到|换成|换到|改一下|"
    r"correction\b|actually\b|change (?:it|that) to\b)|以.{1,24}为准",
    re.I,
)
_GENERIC = set(
    "记得 之前 先前 当时 上次 最早 回到 复核 上周 说过 提过 告诉 昨天 提到 口头 工具 具回 用工 需口 头回 "
    "继续 可以 改成 还是 那个 那次 那场 怎么 情况 知道 只答 回我 记不 不记 能不 帮忙 聊过 真的 "
    "项目 地址 时间 详细 确认 信息 记住 表格 简单 本地 earlier first previously remember last week month year "
    "tell from give just using reply would could does answer again about when name "
    "pdf docx xlsx pptx csv txt png jpg gif zip jpeg webp".split()
)


def explicit_reference(query):
    return bool(_FIRST.search(query) or _RECALL.search(query))


def _terms_for(query, ignored):
    words = _terms(query[:256]) - ignored - _GENERIC
    # 不按一个普通数量、年份或半截英文字母跨活动匹配。
    return {w for w in words if not w.isascii() or (len(w) >= 3 and not w.isdigit())}


def _matches(rows, runs, words):
    """以活动或轮次为单位计算命中次数。只看普通聊天文字，忽略工具、思考和侧问。"""
    found = {}
    if not words:
        return found
    ascii_query = any(w.isascii() for w in words)
    # 长话题允许按原文中段搜索。先筛掉没有命中的消息，避免为所有历史构造分词集合。
    pattern = re.compile("|".join(map(re.escape, sorted(words))))
    for row in rows:
        key = runs.get(row.get("runId"))
        if not key or row.get("who") == "System" or row.get("aside") or row.get("temporary") or row.get("delegated"):
            continue
        text = row.get("text", "")
        if row.get("attachments"):
            text += " " + " ".join(file.get("name", "") for file in row["attachments"] if isinstance(file, dict))
        if ascii_query:
            text = text.casefold()
        if not pattern.search(text):
            continue
        matches = {w for w in words if w in text}
        if ascii_query:
            matches = {
                w for w in matches if not w.isascii() or re.search(rf"(?<![a-z0-9_]){re.escape(w)}(?![a-z0-9_])", text)
            }
        if matches:
            found.setdefault(key, set()).update(matches)
    return found


def _rank(matches):
    frequency = Counter(term for words in matches.values() for term in words)
    return sorted(
        (
            (sum((3 if term.isascii() else 1) / frequency[term] for term in words), key)
            for key, words in matches.items()
        ),
        key=lambda item: item[0],
        reverse=True,
    )


def earlier(jobs, rows, query, ignored):
    """近期对话没能定位的专名或回指。只在有足够区分度时续接，歧义时不拼接多个活动。"""
    first = _FIRST.search(query)
    reference = _REFERENCE.search(query)
    if not first and not reference and len(jobs) <= 24:
        return None
    words = _terms_for(query, ignored)
    if not first and not (words and (reference or len(words) >= 2 or any(w.isascii() for w in words))):
        return None
    topics, runs = {}, {}
    for job in jobs:
        topic = job.get("activityId")
        if not topic or job.get("scheduleId") or job.get("unstarted") or job.get("dismissed"):
            continue
        if job.get("status") == "completed" and not job.get("scheduleCreated") and not preference(job.get("task", "")):
            topics[topic] = job
            runs[job["id"]] = topic
    if first:
        return next(
            (topics[runs[row["runId"]]] for row in rows if row.get("who") == "User" and row.get("runId") in runs), None
        )
    matches = _matches(rows, runs, words)
    if not matches:
        return None
    ranked = _rank(matches)
    high, topic = ranked[0]
    if len(ranked) > 1 and high - ranked[1][0] < 0.9:
        return None
    if high >= (1 if reference else 2):
        return topics[topic]
    return None


def named_pairs(ids, pairs, query, ignored):
    """单个活动内找出最相关的旧问答和相邻订正。结果按时间倒序，优先使用较新的答复。"""
    words = _terms_for(query, ignored)
    if not words:
        return []
    matches = _matches((row for rid in reversed(ids) for row in pairs[rid]), {k: k for k in ids}, words)
    hits = [rid for _, rid in _rank(matches) if len(matches[rid]) >= 2 or any(w.isascii() for w in matches[rid])]
    if not hits:
        return []
    # 用户更正时可能只重复事项名，先保留最近一次有明确共同主题的答复，
    # 不能因为早期问题与本次问法更相近，就用旧值覆盖后来的答复。
    hitset = set(hits)
    newest = next(rid for rid in reversed(ids) if rid in hitset)
    start = next(i for i, rid in enumerate(ids) if rid in hitset)
    preferred = [newest, hits[0]]
    for i in range(len(ids) - 1, start, -1):
        if _CORRECTION.search(pairs[ids[i]][0].get("text", "").strip()):
            preferred.extend(ids[i : i + 2])
            break
    keep = list(dict.fromkeys([*preferred, *hits]))[:3]
    return [rid for rid in reversed(ids) if rid in keep]


def relevant(rows, query, ignored, quoted=()):
    """选完整问答作为活动上下文。保留起点、最近进展、直接引用、最近材料和命中的早期问答。"""
    ids = list(dict.fromkeys(r["runId"] for r in rows))
    if len(ids) <= 20:
        return rows
    keep = {ids[0], *ids[-8:]}
    # “更正一下，改到南厅”常常不重复话题名。即使中间聊了许多轮，也要优先保留订正。
    material = None
    revisions = 0
    for row in reversed(rows):
        if row.get("who") != "User":
            continue
        if not material and row.get("attachments"):
            material = row["runId"]
            keep.add(material)
        if revisions < 3 and _CORRECTION.search(row.get("text", "").strip()):
            keep.add(row["runId"])
            revisions += 1
        if material and revisions >= 3:
            break
    if quoted:
        keep.update(row["runId"] for row in rows if row.get("id") in quoted)
    matches = _matches(rows, {key: key for key in ids}, _terms_for(query, ignored))
    # 同一事实多次更正时，最近一次同等相关的更新优先。连同下一轮保留简短订正。
    positions = {key: i for i, key in enumerate(ids)}
    related = [key for _, key in _rank(dict(reversed(matches.items()))) if key not in keep]
    for key in related[:4]:
        index = positions[key]
        keep.update(ids[index : index + 2])
    return [r for r in rows if r["runId"] in keep]
