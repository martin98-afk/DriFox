"""按需检索本项目的任务方法。摘要与详情分开，详情每次都按当前权限重新解析。"""

import re
import sqlite3
import time
from contextlib import closing
from functools import lru_cache

import orjson

from app.core.services import capability_learning as learning
from app.core.services import capability_lessons as lessons
from app.core.services import capability_methods as methods
from app.tools.registry import ToolRegistry

_EMPTY = "没有可用的相关方法。请根据本次目标和实际结果选择工具。"


def _match(item, task, query, vector, scope):
    if item["kind"] == "answer":
        # 字段相同也可能来自不同来源。模型可以缩写，但不允许覆盖用户指定的查询对象。
        if task and (task.kind != "answer" or learning._similarity(task.vector, item["features"]) < 0.72):
            return 0
        if learning.acceptance.answer_target(query) or not task:
            return learning._similarity(vector, item["features"])
        return 1 if re.search(r"\b" + re.escape(item["subject"]) + r"\b", query, re.I | re.ASCII) else 0
    if learning.acceptance.answer_target(query):
        return 0
    topic = methods.subject(query, [])
    if topic and item["subject"] and topic != item["subject"]:
        return 0
    if any(re.search(r"\b" + re.escape(key[1]) + r"\b", query, re.I | re.ASCII) for key, _, _ in item["route"]):
        return 0.95
    title = methods.title(item)
    return max(
        learning._similarity(vector, item["features"]),
        learning._similarity(vector, learning._vector(title, scope)),
        0.8 if topic and topic == item["subject"] else 0,
    )


def _tool_matches(scope, query, vector, reference, revision, blocked):
    """没有任务方法时仍可取回单项经验。已归入方法的成员不能借此绕过暂停。"""
    from app.core.services.capability_experience import _card

    grouped = {}
    samples = learning._history(scope)
    for (stamp, event), (identity, items) in zip(samples, lessons.paths(scope, [ev for _, ev in samples])):
        lesson = event["_lesson"]
        if identity == lesson and lesson not in blocked:
            grouped.setdefault(lesson, []).append((stamp, scope, event, lesson, items))
    for lesson, entries in grouped.items():
        stamp, _, event, _, items = entries[0]
        token = learning._digest(("tool", lesson, stamp))[:16]
        if reference and reference != token:
            continue
        if len(items) > 4 or any(i.get("criterion") == "answer" for i in items):
            continue
        route = [(i["key"], i["revision"], i.get("criterion")) for i in items]
        if not methods.available({"route": route}, revision):
            continue
        card = _card(entries, event["_mode"])
        score = (
            1.0
            if reference or query in card["tools"]
            else max(
                learning._similarity(vector, event["features"]),
                learning._similarity(vector, learning._vector(card["title"], scope)),
            )
        )
        if score < 0.45:
            continue
        label = f"工具 · {card['title'][:36]} · {card['stage']}"
        if reference:
            text = f"{label}（{' → '.join(card['tools'])}）。{card['advice']}{card['effect']}本次需重新核验。"
        else:
            text = f"{token} {label}"
        yield (card["mode"] == "prefer", score, bool(card["verified"]), stamp), text[:400]


def search(context, ctx, queries, reference, page, size):
    events = context["events"]
    path = learning._db_path()
    if not path.is_file() or not learning._preparer(context, ctx["denied_tools"]):
        return _EMPTY
    scope = learning._scope(context)
    task = getattr(events, "_task_path", None)
    if task and task.scope != scope:
        return _EMPTY
    registry = ToolRegistry.get_instance()

    @lru_cache(maxsize=256)
    def revision(key):
        name = key[1]
        entry = registry.get(name)
        if not entry or not ctx["allow_deferred"](name):
            return None
        if entry.team_only and not context["tool_executor"]._check_team_member(events.sid):
            return None
        return learning._digest((entry.source, entry.description, entry.schema.get("function")))

    with closing(sqlite3.connect(path, timeout=0.1)) as db:
        db.execute("BEGIN")
        settings = lessons.modes(db, scope)
        excluded = learning.excluded_traces(db)
        rows = db.execute(
            "SELECT stamp,sample FROM observations WHERE scope=? AND stamp>=? ORDER BY id DESC LIMIT ?",
            (scope, time.time() - 30 * learning._DAY, learning._LIMIT),
        )
        history = methods.groups(scope, ((t, orjson.loads(raw)) for t, raw in rows), excluded)

    query = " ".join(queries)[:512]
    vector = learning._vector(query, scope)
    found = []
    for lesson, trials in history.items():
        item = methods.current(trials)
        token = methods.reference(lesson, trials)
        if reference and reference != token:
            continue
        if settings.get(lesson) == "pause" or any(settings.get(m) == "pause" for m in item["members"]):
            continue
        if not methods.available(item, revision):
            continue
        if (
            reference
            and item["kind"] == "answer"
            and task
            and (task.kind != "answer" or learning._similarity(task.vector, item["features"]) < 0.72)
        ):
            continue
        if not reference:
            score = _match(item, task, query, vector, scope)
            if score < 0.35:
                continue
        card = methods.card(scope, lesson, trials, settings.get(lesson, "auto"))
        state = "步骤已核验，目标待验证" if card.get("operation") else card["stage"]
        label = f"{card['title']} · {state}"
        if reference:
            if item["issue"]:
                return f"{label}。暂停沿用。{card['advice']}请重新核验。"
            if (
                task
                and (item["proof"] or item.get("action"))
                and task.kind == item["kind"]
                and task.subject == item["subject"]
                and learning._similarity(task.vector, trials[-1][1]["features"]) >= 0.72
                and not task.rows
                and task.method_id in ("", lesson)
            ):
                task.offered = tuple(tuple(k) for k, _, _ in item["route"])
                task.method_id = lesson
            route = " → ".join(card["tools"])
            return f"{label}（{route}）。{card['advice']}{card['effect']}仅供参考，按本次权限和目标重新验证。"[:400]
        rank = (card["mode"] == "prefer", score, bool(item["proof"]), trials[0][0])
        found.append((rank, f"{token} {label}"))
    if not found and not (task and task.kind == "answer") and not learning.acceptance.answer_target(query):
        blocked = {member for trials in history.values() for _, item in trials for member in item["members"]}
        found.extend(_tool_matches(scope, query, vector, reference, revision, blocked))
        if reference and found:
            return found[0][1]
    start = (page - 1) * size
    batch = sorted(found, reverse=True)[start : start + size]
    if not batch:
        return _EMPTY
    more = f" 更多见 page={page + 1}。" if start + size < len(found) else ""
    return "\n".join([line for _, line in batch] + ["用 mode=experience 和 experience_id 展开步骤与依据。" + more])
