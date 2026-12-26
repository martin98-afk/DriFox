"""按本轮实际命中项记录结果。持久层不保存提问、模型原文、会话 ID 或记忆正文。"""

from __future__ import annotations

import json
import re
import secrets
import threading
import time
from collections import Counter, OrderedDict
from datetime import datetime
from functools import lru_cache

_LIMIT = 512
_pending = OrderedDict()
_lock = threading.Lock()
LABELS = {
    "recalled": "已召回",
    "used": "模型自报采用",
    "observed": "回答命中约定值",
    "verified": "已验证",
    "failed": "使用失败",
    "irrelevant": "误召回",
    "rejected": "已纠正",
}


def _path(mgr, aid, wd):
    folder = mgr._core_store().project_dir(wd, aid) if wd else mgr.assistant_dir(aid)
    return folder / "feedback.json"


def _key(mgr, aid, wd, sid):
    return mgr.assistant_dir(aid), wd, sid


def _ref(row):
    return row.ref.split(" p", 1)[0].replace(" #", "#") if row.scope == "daily" else row.ref


def observe(mgr, aid, wd, sid, candidates, query, *, reset=False):
    if not sid:
        return
    key = _key(mgr, aid, wd, sid)
    with _lock:
        if reset:
            _pending.pop(key, None)
        if not candidates:
            return
        batch = _pending.setdefault(key, {})
        _pending.move_to_end(key)
        if len(_pending) > 256:
            _pending.popitem(last=False)
        for row, value in candidates:
            if len(batch) >= 24:
                break
            if len(value) < 3 or value.casefold() in query.casefold():
                value = ""
            batch.setdefault(
                row.binding_key.hex(),
                dict(scope=row.scope, ref=_ref(row), status="recalled", value=value, start=time.monotonic()),
            )


def report(mgr, aid, wd, sid, scope, ref, outcome):
    if outcome not in ("used", "failed", "irrelevant"):
        raise ValueError("模型只能报告 used、failed 或 irrelevant，不能自证成功")
    with _lock:
        batch = _pending.get(_key(mgr, aid, wd, sid), {})
        matches = [item for item in batch.values() if item["scope"] == scope and item["ref"] == ref]
        if len(matches) != 1:
            raise ValueError("只能反馈本会话本轮命中的唯一条目，请先用 recall 核对")
        matches[0]["status"] = outcome
    return "已登记，回答完成后计入反馈。"


@lru_cache(maxsize=24)
def _load(path, stamp):
    if stamp == "empty":
        return []
    if path.stat().st_size > 1024 * 1024:
        raise ValueError("feedback.json 异常超大")
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list) or not all(
        isinstance(e, dict)
        and e.get("status") in LABELS
        and e.get("scope") in ("global", "project", "daily")
        and all(isinstance(e.get(k), str) for k in ("key", "id", "ref", "at"))
        and (e["scope"] != "daily" or re.fullmatch(r"\d{4}-\d{2}-\d{2}#[1-9]\d{0,7}", e["ref"]))
        and isinstance(e.get("source", ""), str)
        for e in raw
    ):
        raise ValueError("无法读取 feedback.json")
    return raw[-_LIMIT:]


def history(mgr, aid, wd):
    path = _path(mgr, aid, wd)
    return _load(path, mgr._core_store().memory_fingerprint(path))


def _commit(mgr, aid, wd, rows):
    mgr._core_store()._atomic_write(
        _path(mgr, aid, wd), json.dumps(rows[-_LIMIT:], ensure_ascii=False, separators=(",", ":")) + "\n"
    )


def _event(token, item, source):
    return {
        "at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "key": token,
        "id": secrets.token_hex(8),
        "status": item["status"],
        "scope": item["scope"],
        "ref": item["ref"],
        "source": source,
    }


def finish(mgr, aid, wd, sid, answer, reason):
    with _lock:
        batch = _pending.pop(_key(mgr, aid, wd, sid), {})
    if not batch or reason != "completed" or not answer:
        return []
    rows = []
    for token, item in batch.items():
        if time.monotonic() - item["start"] > 86400:
            continue
        value = item["value"]
        if item["status"] == "recalled" and value:
            pattern = r"(?<![a-zA-Z0-9_])" + re.escape(value) + r"(?![a-zA-Z0-9_])"
            if re.search(pattern, answer) and not re.search("不要|禁止|并非|错误|不再|不能|过期|失效|不是", answer):
                item["status"] = "observed"
        rows.append(_event(token, item, "turn"))
    if rows:
        _commit(mgr, aid, wd, [*history(mgr, aid, wd), *rows])
    return rows


def review(mgr, aid, wd, event_id, outcome, source):
    """仅供用户界面和宿主测试断言调用，不能通过 memory_write 自我奖励。"""
    if outcome not in ("verified", "failed", "irrelevant") or source not in ("user", "test"):
        raise ValueError("无效的复核结果或来源")
    rows = list(history(mgr, aid, wd))
    for index, row in enumerate(rows):
        if row["id"] == event_id:
            if row["status"] == "rejected" or (source == "test" and row["status"] not in ("used", "observed")):
                raise ValueError("该条目无法由当前来源复核")
            rows[index] = dict(row, status=outcome, source=source, previous=row.get("previous", row["status"]))
            _commit(mgr, aid, wd, rows)
            return
    raise ValueError("记录已过期，请重新加载")


def corrected(mgr, aid, wd, row, new):
    token = row.binding_key.hex()
    with _lock:
        for key, batch in _pending.items():
            if key[0] == mgr.assistant_dir(aid) and (row.scope == "global" or key[1] == wd):
                batch.pop(token, None)
    item = dict(scope=row.scope, ref=row.ref, status="rejected")
    event = dict(_event(token, item, "correction"), replacement=new.binding_key.hex())
    _commit(mgr, aid, wd, [*history(mgr, aid, wd), event])


def weights(mgr, aid, wd):
    scores = Counter()
    try:
        for event in history(mgr, aid, wd):
            scores[event["key"]] += {"verified": 2, "failed": -3, "irrelevant": -2}.get(event["status"], 0)
    except OSError, ValueError, TypeError:
        return {}
    return {k: min(4, max(-6, v)) for k, v in scores.items() if v}


def clear(mgr, aid):
    with _lock:
        for key in list(_pending):
            if key[0] == mgr.assistant_dir(aid):
                del _pending[key]


def quality(mgr, aid, wd, rows, blocked):
    data = history(mgr, aid, wd)
    counts = Counter(e["status"] for e in data)
    total = len(data) - counts["rejected"]
    used = sum(counts[k] for k in ("used", "observed", "verified", "failed"))
    rated = counts["verified"] + counts["failed"]
    duplicates = len(rows) - len({r.folded[0].strip() for r in rows})
    expired = sum(v == "已过期" for v in blocked.values())
    conflicts = sum(v.startswith("冲突") for v in blocked.values())

    def ratio(a, b):
        return f"{a}/{b} ({a / b:.1%})" if b else "暂无样本"

    return (
        f"长期条目 {len(rows)} · 重复 {ratio(duplicates, len(rows))} · 过期 {ratio(expired, len(rows))} · 冲突 {conflicts} 条\n"
        f"召回 {total} · 采用信号 {used} · 已验证 {counts['verified']} · 失败 {counts['failed']} · 纠正 {counts['rejected']}\n"
        f"已标误召回 {ratio(counts['irrelevant'], total)} · 有效复用 {ratio(counts['verified'], total)}"
        f" · 已评结果成功 {ratio(counts['verified'], rated)}"
    )
