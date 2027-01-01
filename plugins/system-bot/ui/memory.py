"""仅建议保存用户亲自输入的短偏好。确认前不写入长期记忆，不额外调用模型。"""

import re

from .store import memory_key, now, uid

LIMIT = 20_000
_EXPLICIT = re.compile(
    r"^(?:(?:请|帮我)?记住(?:一下)?|更正记忆|更正(?=\s*[：:]|[^，。！？\n]{1,28}改[为成])|更新记忆|remember(?: that)?)\s*[：:,，]?\s*",
    re.I,
)
_PREFERENCE = re.compile(r"^(?:以后|今后|从现在起|我习惯|我偏好|我希望以后|每次都|I prefer\b|from now on\b)", re.I)
_SENSITIVE = re.compile(
    r"密码|口令|验证码|密钥|私钥|令牌|身份证|银行卡|不要记|别记|无需记|不用记|不要保存|"
    r"password|secret|token|api[ _-]?key|bearer\s+|sk-[\w-]{8,}|\d{11,}|https?://",
    re.I,
)


def preference(text):
    return bool(_EXPLICIT.match(text) or _PREFERENCE.match(text))


def suggestion(data, target, row):
    text = row["text"].strip()
    if (
        data["prefs"].get("memoryReview") is False
        or row.get("who") != "User"
        or row.get("botId")
        or row.get("aside")
        or row.get("attachments")
        or row.get("references")
        or not 3 <= len(text) <= 360
        or any(c in text for c in "\n\r`?？")
        or _SENSITIVE.search(text)
    ):
        return None
    match = _EXPLICIT.match(text)
    if not match and not _PREFERENCE.match(text):
        return None
    value = text[match.end() :] if match else text
    if len(value) < 2:
        return None
    topic = ""
    if pair := re.fullmatch(r"([^：:，。]{1,28}?)\s*(?:[：:]|改成|改为)\s*(.+)", value):
        topic = re.sub(r"^(?:以后|今后)", "", pair[1]).strip()
        if topic:
            value = pair[2].strip()
    scope = "group" if "members" in target else "own"
    entries = [e for e in data["memories"].get(memory_key(target), []) if e.get("scope", "own") == scope]
    if any(e.get("topic", "") == topic and e["text"] == value for e in entries):
        return None
    previous = [e for e in entries if topic and e.get("topic") == topic]
    if len(previous) > 1 or (previous and not previous[0].get("id")):
        return None
    result = dict(text=value, topic=topic, scope=scope)
    if previous:
        result.update(replaceId=previous[0]["id"], before=previous[0]["text"])
    return result


def decide(data, target, row, payload):
    if not row.get("suggestMemory") or payload.get("action") not in ("save", "dismiss"):
        raise ValueError("这条记忆建议已处理或不存在。")
    if payload["action"] == "save":
        candidate = suggestion(data, target, row)
        if not candidate or candidate != payload.get("suggestion"):
            raise ValueError("原记忆已变化，请重新核对后再保存。")
        entries = data["memories"].setdefault(memory_key(target), [])
        if "replaceId" in candidate:
            entry = next(
                e
                for e in entries
                if e.get("id") == candidate["replaceId"] and e.get("scope", "own") == candidate["scope"]
            )
        else:
            entry = dict(id=uid())
            entries.append(entry)
        entry.update(
            text=candidate["text"],
            topic=candidate["topic"],
            scope=candidate["scope"],
            added=now(),
            source="聊天中确认",
            evidence=row["text"],
            lineId=row["id"],
        )
    row.pop("suggestMemory")


def _terms(text):
    folded = text.casefold()
    words = set(re.findall(r"[a-z0-9_]{2,}", folded))
    for chunk in re.findall(r"[一-鿿]+", folded):
        words.update(chunk[i : i + 2] for i in range(len(chunk) - 1))
    return words


def memory_for(data, bot, room, query):
    """群聊不带入成员私聊记忆。超预算时优先保留命中主题的整条记忆，同分取最近。"""
    key = memory_key(room or bot)
    fixed = "" if room else (bot.get("memory") or "").strip()
    budget = max(0, LIMIT - len(fixed) - bool(fixed))
    entries = []
    for owner, rows in data["memories"].items():
        for row in rows:
            if owner != key and row.get("scope") != "team":
                continue
            topic = row.get("topic") or ""
            text = (topic + "：" if topic else "") + row["text"]
            entries.append((text, topic, row.get("added") or ""))
    if sum(len(e[0]) + 1 for e in entries) > budget:
        terms = _terms(query[:4096])

        def score(entry):
            text, topic, added = entry
            return len(terms & _terms(topic)) * 3 + len(terms & _terms(text)), added

        entries = sorted(reversed(entries), key=score, reverse=True)
    chosen = [fixed] if fixed else []
    for text, _, _ in entries:
        if len(text) <= budget:
            chosen.append(text)
            budget -= len(text) + 1
    return "\n".join(chosen)
