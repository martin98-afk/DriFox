"""学习本轮实际调用的常驻和按需能力。项目和角色隔离，不存对话、参数、工具输出。"""

from __future__ import annotations

import hashlib
import math
import os
import sqlite3
import threading
import time
from collections import defaultdict, deque
from contextlib import closing
from dataclasses import dataclass, field
from functools import lru_cache
from uuid import uuid4

import orjson
from loguru import logger

from app.core.services import capability_acceptance as acceptance
from app.core.tools.execution_context import get_active_tool_context
from app.tools.capability_index import task_features
from app.utils.app_paths import get_app_data_dir

_DAY = 86400
_LIMIT = 2048
_LOCK = threading.RLock()


def _digest(value):
    return hashlib.blake2b(orjson.dumps(value, option=orjson.OPT_SORT_KEYS), digest_size=16).hexdigest()


def _vector(query, scope):
    features = task_features(query)
    norm = math.sqrt(sum(w * w for w in features.values()))
    return {_digest((scope, term)): round(w / norm, 5) for term, w in features.items()}


def _similarity(left, right):
    return sum(value * right.get(term, 0) for term, value in left.items())


def _db_path():
    return get_app_data_dir() / "capability-learning.sqlite3"


def excluded_traces(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='excluded_traces'").fetchone():
        return set()
    return {
        row[0] for row in db.execute("SELECT trace FROM excluded_traces WHERE stamp>=?", (time.time() - 30 * _DAY,))
    }


def _history(scope):
    path = _db_path()
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path, timeout=0.1)) as db:
        excluded = excluded_traces(db)
        rows = db.execute(
            "SELECT stamp, sample FROM observations WHERE scope=? AND stamp>=? ORDER BY id DESC LIMIT 256",
            (scope, time.time() - 30 * _DAY),
        )
        return [(stamp, event) for stamp, raw in rows if (event := orjson.loads(raw)).get("trace") not in excluded]


def _store(scope, sample):
    path = _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=0.3)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute(
            "CREATE TABLE IF NOT EXISTS observations "
            "(id INTEGER PRIMARY KEY, scope TEXT NOT NULL, stamp REAL NOT NULL, sample BLOB NOT NULL)"
        )
        now = time.time()
        row = db.execute(
            "INSERT INTO observations(scope,stamp,sample) VALUES(?,?,?)", (scope, now, orjson.dumps(sample))
        )
        db.execute(
            "DELETE FROM observations WHERE stamp < ? OR id <= (SELECT MAX(id) FROM observations) - ?",
            (now - 30 * _DAY, _LIMIT),
        )
        return row.lastrowid


@dataclass
class Advice:
    weights: list[dict] = field(default_factory=list)
    recipe: tuple = ()
    grade: str = "execution"
    reflection: str = ""


def _recommend(scope, vectors, revision):
    """相似任务的近期证据做平滑加权。只接受当前仍可见、定义相同的候选。"""
    from app.core.services import capability_quality as quality

    totals = [defaultdict(lambda: [0.0, 0.0]) for _ in vectors]
    latest = {}
    resolved = set()
    observed = defaultdict(set)
    failures = defaultdict(list)
    now = time.time()
    best = 0.0
    advice = Advice()
    for stamp, event in _history(scope):
        key = tuple(event["key"])
        age = 0.5 ** (max(0, now - stamp) / (7 * _DAY))
        matches = [_similarity(vector, event["features"]) for vector in vectors]
        chain = event.get("chain")
        reason = quality.negative(event)
        if max(matches, default=0) < 0.62 and not reason and not chain:
            continue
        if event["revision"] != revision(key):
            continue
        grade = quality.evidence(event)
        if reason:
            failures[key].append(event["features"])
        for i, score in enumerate(matches):
            if score < 0.62:
                continue
            weight = age * score**2
            success, failure = totals[i][key]
            proofs = observed[i, key, event.get("trace"), event.get("step")]
            if not quality.operation_recovered(event, proofs) and (reason or grade != "execution"):
                latest.setdefault((i, key), (reason, age))
                if i not in resolved:
                    if reason and not advice.reflection:
                        advice.reflection = quality.REASONS[reason]
                    resolved.add(i)
            if not reason:
                # 慢调用和大返回仅作弱修正，不能让一次快速失败胜过成功。
                cost = min(0.12, event["ms"] / 500000 + event["size"] / 1000000)
                strength = {"verified": 2.0, "execution": 0.5}[grade]
                success += strength * weight * (1 - cost)
            else:
                failure += weight * (1 if reason == "error" else 3)
            totals[i][key] = [success, failure]
        if not chain or len(vectors) not in (1, len(chain)):
            continue
        if len(vectors) == 1:
            # 合并成一句的复合任务必须覆盖每个原步骤，单独提到其中一项不能触发整条组合。
            similarities = [_similarity(vectors[0], item["features"]) for item in chain]
            if min(similarities) < 0.45 or sum(v**2 for v in similarities) < 0.76:
                continue
            similarity = min(similarities)
        else:
            similarity = min(_similarity(vec, item["features"]) for vec, item in zip(vectors, chain))
            if similarity < 0.72:
                continue
        keys = tuple(tuple(item["key"]) for item in chain)
        if reason:
            continue
        confidence = {"verified": 0.85, "execution": 0.4}[grade]
        if confidence * age * similarity <= best:
            continue
        # 记录按时间倒序扫描，只让更新的失败否决旧组合。
        if any(
            revision(k) != item["revision"] or any(_similarity(old, item["features"]) >= 0.62 for old in failures[k])
            for k, item in zip(keys, chain)
        ):
            continue
        if grade != "execution":
            # 新交付已覆盖整条路径，旧失败仍影响对应能力的排序，但无需再提示已解决的问题。
            resolved.update(range(len(vectors)))
            for index, member in enumerate(keys):
                latest.setdefault((index if len(vectors) > 1 else 0, member), ("", age))
        best, advice.recipe, advice.grade = confidence * age * similarity, keys, grade
    if advice.recipe and advice.grade == "execution":
        if any(reason and reason != "error" and key in advice.recipe for (_, key), (reason, _) in latest.items()):
            advice.recipe = ()
    for i, rows in enumerate(totals):
        factors = {key: 0.42 * (ok - fail) / (2 + ok + fail) for key, (ok, fail) in rows.items()}
        # 一批旧的调用成功不能淹没最近的验收失败。
        for key in factors:
            reason, age = latest.get((i, key), ("", 0))
            if reason and reason != "error":
                factors[key] = min(factors[key], -0.38 * age)
        if advice.recipe:
            for key in advice.recipe if len(vectors) == 1 else [advice.recipe[i]]:
                factors[key] = factors.get(key, 0) + 0.15 * best
        advice.weights.append(factors)
    return advice


class Discovery:
    """一次查询的一页候选。只有按步骤依次完成的整条路径可复用。"""

    def __init__(self, scope, steps, resolve=None, checks=None):
        self.scope = scope
        self.checks = checks or [None] * len(steps)
        self.trace = uuid4().hex
        self.last: tuple[int, str, str] | None = None
        self.vectors = [_vector(step, scope) for step in steps]
        self.offered = {}
        self.completed = []
        self.pending = set()
        self.retried = set()
        self.answers = []
        self.started = time.monotonic()
        self.seen = set()
        self.attempts = 0
        self.goals = [acceptance.goal(step) for step in steps]
        if resolve is None:
            # 直调不构造候选页，不读取全量目录。
            return

        @lru_cache(maxsize=256)
        def revision(key):
            current = resolve(key)
            return _digest(current) if current is not None else None

        self.revision = revision
        self.advice = _recommend(scope, self.vectors, revision)

    def offer(self, matches):
        # 不能让整个插件目录、工具定义和会话被候选页长期引用。
        revision_for = self.revision
        del self.revision
        for step, kind, schema in matches:
            name = schema["function"]["name"]
            if kind == "service" or len(name) > 160 or not self.vectors[step - 1]:
                continue
            key = (kind, name)
            if revision := revision_for(key):
                self.offered[key] = (step - 1, revision)

    def begin(self, key):
        if key not in self.offered or time.monotonic() - self.started > 900:
            return None
        step, revision = self.offered.pop(key)
        self.attempts += 1
        self.seen.add(key)
        # 并行完成顺序不能作为依赖关系的证据。
        serial = not self.pending and len(self.completed) == step
        self.pending.add(key)
        return Attempt(self, key, revision, step, serial, time.monotonic())


@dataclass
class Attempt:
    discovery: Discovery
    key: tuple
    revision: str
    step: int
    serial: bool
    start: float
    automatic: acceptance.Condition | None = None
    auxiliary: bool = False

    def finish(self, result, events, call_id):
        from app.core.services import capability_quality as quality

        run = self.discovery
        run.pending.discard(self.key)
        answers = []
        declared = run.checks[self.step]
        check = quality.evaluate(declared, self.key, result, answers)
        if self.automatic:
            # 兼容原有显式验收。更宽松的字符串匹配不能掩盖实际未写入或测试失败。
            proof = self.automatic.evaluate(result, answers)
            if (
                not declared
                or proof in quality.FAILURES
                or (declared[0] == "exit_zero" and self.automatic.kind == "test" and proof == "observed")
            ):
                check = proof
        features = _vector(self.key[1], run.scope) if self.auxiliary else run.vectors[self.step]
        item = {"features": features, "key": self.key, "revision": self.revision, "check": check}
        ok = bool(result and result.success)
        content = getattr(result, "content", None)
        event: dict = dict(
            item,
            ok=ok,
            trace=run.trace,
            step=self.step,
            origin="direct" if run is getattr(events, "_direct_run", None) else "discovery",
            criterion=self.automatic.kind if self.automatic else (declared[0] if declared else ""),
            ms=int((time.monotonic() - self.start) * 1000),
            size=len(content) if isinstance(content, str) else 0,
        )
        # 派发成功只能说明代理接受了任务，不能当作后台任务已完成。
        if reason := quality.negative(event):
            quality.request_correction(events, run.trace, self.step, reason)
            # 允许模型修正参数后复核一次。只恢复观察资格，宿主不重放调用。
            if (
                self.serial
                and (declared or self.automatic or run is getattr(events, "_direct_run", None))
                and self.key not in run.retried
            ):
                run.retried.add(self.key)
                run.offered[self.key] = (self.step, self.revision)
        elif self.serial and self.key[0] != "agent" and self.step == len(run.completed):
            quality.clear_correction(events, run.trace, self.step)
            run.answers.extend(answers)
            run.completed.append(item)
            if len(run.completed) == len(run.vectors):
                event["complete"] = all(part["check"] == "verified" for part in run.completed)
                if event["complete"] or run.answers:
                    events._quality_pending = (run.trace, self.step, "verified")
                if len(run.completed) > 1:
                    event["chain"] = run.completed
        rowid = _store(run.scope, event)
        if not (self.auxiliary and run.last and len(run.completed) == len(run.vectors) and not quality.negative(event)):
            run.last = (rowid, run.trace, _digest(call_id)) if rowid and call_id else None
        return rowid


def _enabled(context, events):
    from app.utils.config import Settings

    return (
        events is not None
        and not getattr(events, "closed", False)
        and events.sid
        and events.sid == context.get("session_id")
        and Settings.get_instance().ai_capability_management.value is True
    )


def _scope(context):
    return _digest((context["project"], os.path.normcase(os.path.abspath(context["workdir"])), context["agent_name"]))


def attach(ctx):
    """仅由宿主为内置检索入口提供当轮接口，临时会话、关闭接管和角色禁用时不学习。"""
    if prepare := _preparer(get_active_tool_context(), ctx["denied_tools"]):
        ctx["prepare_discovery"] = prepare


def _preparer(context, denied):
    events = context.get("events")
    if events is None or not _enabled(context, events) or "manage_capabilities" in denied:
        return
    backend = context["tool_executor"]._backend
    if backend and getattr(backend.get_current_session(events.sid), "is_temp", False):
        return
    scope = _scope(context)

    def prepare(steps, resolve, checks=None):
        from app.core.services.capability_quality import parse_checks

        criteria = parse_checks(checks, len(steps))
        token = object()
        with _LOCK:
            events._capability_discovery = None
            events._discovery_token = token
        try:
            discovery = Discovery(scope, steps, resolve, criteria)
        except Exception as exc:
            logger.debug(f"[能力检索] 经验不可用，使用基础排序 {type(exc).__name__}")
            return None
        with _LOCK:
            if events._discovery_token is token:
                events._capability_discovery = discovery
        return discovery

    return prepare


def _turn_context(events, executor):
    sid = events.sid
    backend = executor._backend
    get_project = getattr(backend, "get_session_project", None)
    return dict(
        events=events,
        session_id=sid,
        tool_executor=executor,
        project=str(get_project(sid) or "") if callable(get_project) else "",
        workdir=executor._resolve_session_workdir(sid),
        agent_name=executor._current_agent_name(None, sid),
    )


def offer_hint(events, executor, denied, entries, steps, serial=False):
    """首轮提示同样只学习模型随后真正使用的候选。显式搜索会替换提示。"""
    if getattr(events, "_capability_discovery", None):
        return None
    try:
        context = _turn_context(events, executor)
        prepare = _preparer(context, denied)
        if not prepare:
            return None
        visible = {("tool", e.name): (e.source, e.description, e.schema.get("function")) for e in entries}
        run = prepare(steps, visible.get)
        if run:
            run.offer([(i if serial else 1, "tool", e.schema) for i, e in enumerate(entries, 1)])
            return run.advice
    except Exception as exc:
        logger.debug(f"[能力提示] 跳过经验 {type(exc).__name__}")
    return None


def bind_task(events, worker):
    """主对话只在用户轮次发生变化时绑定任务。候选发现与直调共用执行观察。"""
    from app.core.conversation.message_content import content_to_text, user_turn_id
    from app.tools.tool_name_mapper import ToolNameMapper

    if events.child or not events.sid or events.closed or events.allowed_tools is not None:
        return
    active = getattr(worker, "_live_session_messages", None) or getattr(worker, "session_messages", None)
    if not isinstance(active, list) or not active:
        return
    message = next(
        (
            msg
            for msg in reversed(active)
            if user_turn_id(msg) and not msg.get("_hook_injected") and not msg.get("_hook_event")
        ),
        None,
    )
    turn = user_turn_id(message)
    if not message or not turn or turn == getattr(events, "_learning_turn", None):
        return
    if getattr(events, "_learning_turn", None):
        events._capability_discovery = events._direct_run = events._quality_pending = events._quality_latest = None
    events._learning_turn = turn
    events._direct_task = None
    if not _enabled({"session_id": events.sid}, events):
        return
    text = content_to_text(message["content"], include_image_placeholder=False).strip()
    if not text:
        return
    steps = acceptance.task_steps(text)
    if not steps:
        return
    visible = {ToolNameMapper.to_native(s["function"]["name"]) for s in worker.tools}
    events._direct_task = (steps, visible, time.monotonic())
    if not events.steering and _db_path().is_file():
        return _prior_advice(events, worker.tool_executor, steps, visible)


def _prior_advice(events, executor, steps, visible):
    """无需检索也能复用最近的修正经验，仅读取当前可见且定义未变的工具。"""
    from app.tools.registry import ToolRegistry

    context = _turn_context(events, executor)
    denied = executor._denied_tools_for_call(None, events.sid)
    if not _preparer(context, denied):
        return ""
    registry = ToolRegistry.get_instance()

    @lru_cache(maxsize=256)
    def revision(key):
        kind, name = key
        if kind == "tool" and name in visible and name.lower() not in denied and (entry := registry.get(name)):
            return _digest((entry.source, entry.description, entry.schema.get("function")))
        return None

    scope = _scope(context)
    advice = _recommend(scope, [_vector(step, scope) for step in steps], revision)
    if advice.reflection:
        return "同类任务上次未通过核验。" + advice.reflection
    if advice.recipe and advice.grade == "verified" and len(advice.recipe) <= 3:
        names = [name for _, name in advice.recipe]
        if all(name.isidentifier() and len(name) <= 40 for name in names):
            return "同类任务曾按顺序通过验收，可参考 " + " → ".join(names) + "。请核对本次目标和权限。"
    return ""


def _direct_attempt(context, events, key, entry):
    task = getattr(events, "_direct_task", None)
    if not task or key[0] not in ("tool", "mcp"):
        return None
    steps, visible, started = task
    name = key[1]
    if name not in visible or name in ("tool_search", "tool_execute", "manage_capabilities", "question"):
        return None
    if time.monotonic() - started > 900 or getattr(events, "allowed_tools", None) is not None:
        return None
    executor = context["tool_executor"]
    denied = executor._denied_tools_for_call(None, events.sid)
    if name.lower() in denied or ("mcp" in denied and key[0] == "mcp") or not _preparer(context, denied):
        return None
    if entry:
        revision = _digest((entry.source, entry.description, entry.schema.get("function")))
        intent = (entry.metadata or {}).get("discovery_intent")
    elif key[0] == "mcp":
        manager = getattr(executor._builtin_tools, "mcp_manager", None)
        target = manager.nested_target(name) if manager else None
        if not target:
            return None
        revision, intent = _digest(target[0]), None
    else:
        return None
    run = getattr(events, "_direct_run", None)
    if run is None:
        run = events._direct_run = Discovery(_scope(context), steps)
    if run.scope != _scope(context) or key in run.pending or run.attempts >= 16:
        return None
    if key in run.offered:
        if run.offered[key][1] != revision:
            return None
        return run.begin(key)
    matches = [i for i, goal in enumerate(run.goals) if (intent and goal.intent == intent) or name in steps[i].split()]
    index = next((i for i in matches if i >= len(run.completed)), None)
    if index is None:
        if key in run.retried:
            return None
        index = matches[-1] if matches else 0
    if not run.vectors[index]:
        return None
    run.offered[key] = (index, revision)
    attempt = run.begin(key)
    if (
        attempt
        and not matches
        and (len(steps) > 1 or (intent and (run.goals[index].intent or run.goals[index].answer)))
    ):
        # 辅助调用、乱序调用不能拼成依赖链。
        attempt.serial = False
        attempt.auxiliary = True
    return attempt


def begin(tool, args, *, entry=None):
    context = get_active_tool_context()
    events = context.get("events")
    run = getattr(events, "_capability_discovery", None)
    if context.get("nested") or (not run and not getattr(events, "_direct_task", None)):
        return None
    try:
        if not _enabled(context, events) or (run and run.scope != _scope(context)):
            return None
        key = ("mcp" if tool.startswith("mcp__") else "tool", tool)
        if tool == "skill":
            key = ("skill", args.get("name"))
        elif tool == "subagent":
            key = ("agent", args.get("agent"))
        with _LOCK:
            attempt = run.begin(key) if run else None
            if not attempt and not (run and key in run.seen):
                attempt = _direct_attempt(context, events, key, entry)
            if attempt:
                plan = attempt.discovery
                target = plan.goals[attempt.step]
                direct = getattr(events, "_direct_task", None)
                if direct and plan is not getattr(events, "_direct_run", None):
                    # 目标约束来自当前用户请求，不能由检索词自行指定。
                    target = (
                        acceptance.goal(direct[0][attempt.step])
                        if len(direct[0]) == len(plan.goals)
                        else acceptance.Goal()
                    )
                elif not direct or attempt.auxiliary:
                    target = acceptance.Goal()
                attempt.automatic = acceptance.infer(
                    target, key, args, getattr(entry, "source", ""), context["workdir"]
                )
                if attempt.automatic:
                    if (
                        target.tests
                        and attempt.automatic.kind == "exit"
                        and plan is getattr(events, "_direct_run", None)
                    ):
                        # 准备命令不能占掉同一步真正的测试调用。
                        attempt.serial = False
                        attempt.auxiliary = True
                    if attempt.automatic.kind == "write":
                        context["verification"] = "verify_write"
                    elif attempt.automatic.kind == "test":
                        context["verification"] = "verify_tests"
                return events, attempt
    except Exception as exc:
        logger.debug(f"[能力检索] 无法关联执行 {type(exc).__name__}")
    return None


def finish(ticket, result):
    if not ticket:
        return
    events, attempt = ticket
    try:
        context = get_active_tool_context()
        cancelled = context.get("cancelled")
        if not _enabled(context, events) or (cancelled and cancelled()) or not context["tool_executor"].is_valid():
            return
        with _LOCK:
            run: Discovery = attempt.discovery
            if run is getattr(events, "_capability_discovery", None) or run is getattr(events, "_direct_run", None):
                rowid = attempt.finish(result, events, context.get("call_id"))
                events._quality_latest = attempt.discovery
                if rowid and attempt.key[0] in ("tool", "skill"):
                    history = vars(context["tool_executor"]).setdefault("_quality_refs", deque(maxlen=128))
                    history.append((events.sid, rowid, run.trace))
    except Exception as exc:
        logger.debug(f"[能力检索] 跳过执行记录 {type(exc).__name__}")
