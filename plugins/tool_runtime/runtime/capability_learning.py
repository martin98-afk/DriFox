"""学习本轮实际调用的常驻和按需能力。项目和角色隔离，不存对话、参数、工具输出。"""

from __future__ import annotations

import hashlib
import math
import os
import re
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

from . import capability_acceptance as acceptance
from ..execution.execution_context import get_active_tool_context
from ..toolkit.capability_index import task_features
from ..dependencies import base_paths

_DAY = 86400
_LIMIT = 2048
_LOCK = threading.RLock()


def _digest(value):
    return hashlib.blake2b(orjson.dumps(value, option=orjson.OPT_SORT_KEYS), digest_size=16).hexdigest()


def _artifact(scope, root, path):
    return _digest((scope, os.path.normcase(os.path.normpath(os.path.join(root, path)))))


def _vector(query, scope):
    features = task_features(query)
    # 字段名相同也可能来自不同数据源。只在同一交付目标内部迁移历史权重、组合和方法。
    if target := acceptance.answer_target(query):
        scope = (scope, "answer", target)
        features["@answer"] = 3
    norm = math.sqrt(sum(w * w for w in features.values()))
    return {_digest((scope, term)): round(w / norm, 5) for term, w in features.items()}


def _similarity(left, right):
    return sum(value * right.get(term, 0) for term, value in left.items())


def _db_path():
    return base_paths.get_app_data_dir() / "capability-learning.sqlite3"


def excluded_traces(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='excluded_traces'").fetchone():
        return set()
    return {
        row[0] for row in db.execute("SELECT trace FROM excluded_traces WHERE stamp>=?", (time.time() - 30 * _DAY,))
    }


@lru_cache(maxsize=64)
def _followups(scope):
    # 固定的短确认语没有独立目标。只比较已知特征，不还原历史任务。
    words = (
        "继续",
        "继续优化",
        "继续改进",
        "继续修复",
        "可以",
        "好的",
        "同意",
        "确认",
        "接着",
        "继续吧",
        "好吧",
        "go ahead",
        "continue",
        "ok",
        "yes",
    )
    return tuple(_vector(word, scope) for word in words)


def is_auxiliary(scope, event):
    """旧版把简短确认语下的操作当作主任务。读取时统一处理，不修改原始证据。"""
    return bool(event.get("auxiliary")) or (
        event.get("origin") == "direct"
        and not event.get("chain")
        and not event.get("complete")
        and event.get("features") in _followups(scope)
    )


def _history(scope):
    path = _db_path()
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path, timeout=0.1)) as db:
        excluded = excluded_traces(db)
        rows = db.execute(
            "SELECT stamp, sample FROM observations WHERE scope=? AND stamp>=? "
            "AND json_extract(CAST(sample AS TEXT), '$.auxiliary') IS NOT 1 ORDER BY id DESC LIMIT 256",
            (scope, time.time() - 30 * _DAY),
        )
        from .capability_lessons import modes, paths

        settings = modes(db, scope)
        samples = [
            (stamp, event)
            for stamp, raw in rows
            if (event := orjson.loads(raw)).get("trace") not in excluded and not is_auxiliary(scope, event)
        ]
        for (_, event), (lesson, _) in zip(samples, paths(scope, [e for _, e in samples])):
            event["_mode"] = settings.get(lesson, "auto")
            event["_lesson"] = lesson
        return [(stamp, event) for stamp, event in samples if event["_mode"] != "pause"]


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
    choices: dict = field(default_factory=dict)
    preferred: bool = False
    alternative: tuple = ()
    hints: tuple = ()

    def unfamiliar(self, ranked, relevance, allowed, seed):
        """在强相关候选中轮换一个无同类经验的安全工具，不自动执行。"""
        if not self.weights or not self.weights[0] or self.recipe or not relevance:
            return None
        best = max(relevance.values(), default=0)
        if best <= 0 or best >= 10000:
            return None
        options = [
            k
            for k in ranked[:64]
            if k[0] == "tool" and k not in self.weights[0] and relevance.get(k, 0) >= best * 0.8 and allowed(k[1])
        ]
        return options[seed % len(options)] if options else None


def _recommend(scope, vectors, revision):
    """相似任务的近期证据做平滑加权。只接受当前仍可见、定义相同的候选。"""
    from . import capability_quality as quality

    totals = [defaultdict(lambda: [0.0, 0.0]) for _ in vectors]
    latest = {}
    resolved = set()
    observed = defaultdict(set)
    failures = defaultdict(list)
    candidates = {}
    wins = defaultdict(set)
    preferred = set()
    execution_votes = set()
    proven = set()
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
        priority = event["_mode"] == "prefer"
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
                if priority:
                    preferred.add((i, key))
                if not chain and score >= 0.76:
                    lesson = event["_lesson"]
                    if grade == "verified":
                        wins[i, key, lesson].add(event["trace"])
                    candidates.setdefault((i, key, lesson), event)
                # 慢调用和大返回仅作弱修正，不能让一次快速失败胜过成功。
                cost = min(0.12, event["ms"] / 500000 + event["size"] / 1000000)
                strength = {"verified": 2.0, "execution": 0.5}[grade]
                vote = (i, key, event.get("trace"))
                # 同一路径内反复探测不等于多次独立成功。
                if grade == "verified":
                    proven.add((i, key))
                if grade == "verified" or vote not in execution_votes:
                    success += strength * weight * (1 - cost)
                execution_votes.add(vote)
            elif reason != "mcp_unavailable":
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
        confidence = {"verified": 0.85, "execution": 0.4}[grade] * (1.7 if priority else 1)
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
        advice.preferred = priority
    if advice.recipe and advice.grade == "execution":
        if any(reason and reason != "error" and key in advice.recipe for (_, key), (reason, _) in latest.items()):
            advice.recipe = ()
    for i, rows in enumerate(totals):
        factors = {key: 0.42 * (ok - fail) / (2 + ok + fail) for key, (ok, fail) in rows.items()}
        # 一批旧的调用成功不能淹没最近的验收失败。
        for key in factors:
            reason, age = latest.get((i, key), ("", 0))
            if (i, key) not in proven:
                # 海量「调用成功」也不能压过明显更匹配的工具。
                factors[key] = min(factors[key], 0.12)
            if reason == "mcp_unavailable":
                # 服务返回了有用的诊断。取消旧成功加成，但目标没启动不能证明选错了工具。
                factors[key] = min(0.0, factors[key])
            elif reason:
                factors[key] = min(factors[key], -0.38 * age if reason != "error" else -0.12 * age)
            elif (i, key) in preferred and factors[key] > 0:
                factors[key] += 0.55
        if advice.recipe:
            for key in advice.recipe if len(vectors) == 1 else [advice.recipe[i]]:
                factors[key] = factors.get(key, 0) + 0.15 * best
        advice.weights.append(factors)
    # 只有相似目标且无未解决失败的单项经验才主动提示。人工优先也不能越过失败。
    for (i, key, lesson), event in candidates.items():
        factor = advice.weights[i].get(key, 0)
        if factor <= 0 or latest.get((i, key), ("",))[0]:
            continue
        if event["_mode"] == "prefer" or len(wins[i, key, lesson]) >= 2:
            advice.choices.setdefault((i, key), (lesson, event))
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
        self.unresolved = False
        self.pending = set()
        self.retried = set()
        self.answers = []
        self.started = time.monotonic()
        self.seen = set()
        self.attempts = 0
        self.rotation = 0
        self.suggested = set()
        self.suggested_recipe = ()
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

    def mark_suggestions(self, advice):
        if advice.recipe and all(k in self.offered for k in advice.recipe):
            self.suggested_recipe = advice.recipe
        for i, key in advice.choices:
            if key in self.offered and self.offered[key][0] == i:
                self.suggested.add(key)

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
    test_command: str = field(default="", repr=False)
    test_edit: bool = False
    artifact: str = ""
    search_root: str = ""

    def _test_evidence(self, data, failed):
        """仅存项目内摘要，不持久化环境变量、路径、用例名或命令。"""
        scope = self.discovery.scope
        coverage = acceptance.retest_scope(self.test_command, data, passed=not failed)
        if coverage and not coverage[1]:
            return {}
        evidence: dict = {"suite": _digest((scope, self.test_command))}
        if coverage:
            launch, targets = coverage
            evidence["test_targets"] = [_digest((scope, launch, target)) for target in sorted(targets)]
            if failed:
                root = get_active_tool_context()["workdir"]
                files = {target.partition("::")[0] for target in targets}
                evidence["test_files"] = [_artifact(scope, root, path) for path in sorted(files)]
        return evidence

    def finish(self, result, events, call_id):
        from . import capability_quality as quality

        run = self.discovery
        run.pending.discard(self.key)
        answers = []
        declared = run.checks[self.step]
        check = quality.evaluate(declared, self.key, result, answers)
        if (
            self.key[0] == "mcp"
            and isinstance(getattr(result, "data", None), dict)
            and result.data.get("mcp_target_unavailable") is True
        ):
            check = "mcp_unavailable"
        elif self.automatic:
            # 兼容原有显式验收。更宽松的字符串匹配不能掩盖实际未写入或测试失败。
            proof = self.automatic.evaluate(result, answers)
            if (
                not declared
                or proof in quality.FAILURES
                or (declared[0] == "exit_zero" and self.automatic.kind == "test" and proof == "observed")
            ):
                check = proof
        from .delivery_evidence import delivery_state

        delivery = delivery_state(getattr(result, "data", None))
        if delivery and delivery[1] != "complete" and result.success:
            # 受理号即使满足内容检查，也不能成为通过验收的范例。
            check = "partial" if delivery[1] == "partial" else "no_evidence"
            answers.clear()
        test_evidence = {}
        if self.test_command and check in ("tests_failed", "observed", "verified"):
            data = result.data if isinstance(getattr(result, "data", None), dict) else {}
            test_evidence = self._test_evidence(data, check == "tests_failed")
            if not test_evidence and check == "verified":
                # 有跳过或筛除的成功摘要只能证明跑过部分用例。
                check = "observed"
        features = _vector(self.key[1], run.scope) if self.auxiliary else run.vectors[self.step]
        criterion = self.automatic.kind if self.automatic else (declared[0] if declared else "")
        item = {
            "features": features,
            "key": self.key,
            "revision": self.revision,
            "check": check,
            "criterion": criterion,
        }
        ok = bool(result and result.success)
        content = getattr(result, "content", None)
        event: dict = dict(
            item,
            evidence_version=2,
            ok=ok,
            trace=run.trace,
            step=self.step,
            origin="direct"
            if run is getattr(events, "_direct_run", None) and self.key[1] in events._direct_task[1]
            else "discovery",
            auxiliary=self.auxiliary,
            reuse=self.key in run.suggested and not self.auxiliary,
            ms=int((time.monotonic() - self.start) * 1000),
            size=len(content) if isinstance(content, str) else 0,
        )
        task = getattr(events, "_task_path", None)
        if task and call_id and task.scope == run.scope:
            task.tag(event, events._learning_turn, call_id, self.start)
            if self.search_root and ok and check == "unchecked":
                data = getattr(result, "data", None)
                refs = data.get("refs") if isinstance(data, dict) else None
                if isinstance(refs, dict):
                    event["hits"] = [
                        _artifact(run.scope, self.search_root, path)
                        for path in list(refs)[:16]
                        if isinstance(path, str)
                    ]
            if self.artifact:
                event["artifact"] = self.artifact
            if self.test_edit:
                event["test_edit"] = True
            if quality.negative(event):
                from .capability_methods import cause

                if category := cause(result):
                    event["cause"] = category
            event.update(test_evidence)
            if self.automatic and not declared and check == "verified":
                event["automatic_proof"] = True
        # 探活失败后，连续执行本地诊断时提醒一次。只跟踪同一轮，不重试或启动程序。
        problem = getattr(events, "_mcp_problem", None)
        if check == "mcp_unavailable":
            events._mcp_problem = (self.key, 0)
        elif problem and self.key == problem[0] and ok and check in ("observed", "verified"):
            events._mcp_problem = None
        elif problem and self.key[0] == "tool" and self.key[1] in ("bash", "write", "edit", "multi_edit"):
            count = problem[1] + 1
            events._mcp_problem = (problem[0], count)
            if count >= 3 and not quality.negative(event) and not getattr(events, "_quality_pending", None):
                quality.request_correction(events, run.trace, self.step, "mcp_detour")
                events._mcp_problem = None
        # 派发成功只能说明代理接受了任务，不能当作后台任务已完成。
        if reason := quality.negative(event):
            run.unresolved = True
            # 工具结果已给出辅助检索错误或命令退出码。额外的当轮提示会在追问时
            # 改写 Anthropic 合并后的 tool_result 消息，还会覆盖同批待处理的验收提醒。
            data = getattr(result, "data", None)
            code = data.get("exit_code") if isinstance(data, dict) else None
            reported_error = criterion == "page" or (criterion == "exit" and type(code) is int and code != 0)
            if not (self.auxiliary and not declared and reason == "error" and reported_error):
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
            run.unresolved = False
            quality.clear_correction(events, run.trace, self.step)
            run.answers.extend(answers)
            run.completed.append(item)
            if len(run.completed) == len(run.vectors):
                event["complete"] = all(part["check"] == "verified" for part in run.completed)
                if event["complete"] or run.answers:
                    events._quality_pending = (run.trace, self.step, "verified")
                if len(run.completed) > 1:
                    event["chain"] = run.completed
                    event["reuse"] = tuple(part["key"] for part in run.completed) == run.suggested_recipe
        rowid = _store(run.scope, event)
        if task and rowid and "link" in event:
            task.rows.append((rowid, event))
            del task.rows[:-64]
        if not self.auxiliary:
            run.last = (rowid, run.trace, _digest(call_id)) if rowid and call_id else None
        elif quality.negative(event):
            run.last = None
        if not self.auxiliary or quality.negative(event):
            events._quality_latest = run
        return rowid


def _enabled(context, events):
    from ..dependencies import base_settings

    return (
        events is not None
        and not getattr(events, "closed", False)
        and events.sid
        and events.sid == context.get("session_id")
        and base_settings().ai_capability_management.value is True
    )


def _scope(context):
    return _digest((context["project"], os.path.normcase(os.path.abspath(context["workdir"])), context["agent_name"]))


def attach(ctx):
    """仅由宿主为内置检索入口提供当轮接口，临时会话、关闭接管和角色禁用时不学习。"""
    context = get_active_tool_context()
    if prepare := _preparer(context, ctx["denied_tools"]):
        ctx["prepare_discovery"] = prepare
        events = context["events"]
        if not getattr(events, "child", False) and getattr(events, "allowed_tools", None) is None:

            def lookup(queries, reference, page, size):
                from .capability_recall import search

                try:
                    with _LOCK:
                        spent = getattr(events, "_experience_chars", 0)
                        if spent >= 1000:
                            return "本轮经验已达上限，请依据现有证据继续。"
                        # 并发查询先预留单次详情上限，数据库查询不占用全局锁。
                        turn = getattr(events, "_learning_turn", None)
                        events._experience_chars = spent + 400
                    result = ""
                    try:
                        result = search(context, ctx, queries, reference, page, size)
                    finally:
                        with _LOCK:
                            if turn == getattr(events, "_learning_turn", None):
                                events._experience_chars += len(result) - 400
                    return result if turn == getattr(events, "_learning_turn", None) else "任务已更新，请重新查询。"
                except Exception as exc:
                    logger.debug(f"[经验检索] 本轮不可用 {type(exc).__name__}")
                    return "历史方法暂不可用，请按本次要求选择工具。"

            ctx["lookup_experience"] = lookup


def _preparer(context, denied):
    events = context.get("events")
    if events is None or not _enabled(context, events) or "manage_capabilities" in denied:
        return
    backend = context["tool_executor"]._backend
    if backend and getattr(backend.get_current_session(events.sid), "is_temp", False):
        return
    scope = _scope(context)

    def prepare(steps, resolve, checks=None):
        from .capability_quality import parse_checks

        criteria = parse_checks(checks, len(steps))
        token = object()
        with _LOCK:
            events._capability_discovery = None
            events._discovery_token = token
        try:
            discovery = Discovery(scope, steps, resolve, criteria)
            discovery.rotation = int(
                _digest(getattr(events, "_learning_turn", None) or getattr(events, "turn_id", None) or events.sid)[:8],
                16,
            )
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


def offer_hint(events, executor, denied, entries, steps, serial=False, relevance=None):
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
            if not serial and len(entries) > 3:
                choices = {e.name: e for e in entries}
                ranked = sorted([("tool", n) for n in choices], key=lambda key: -run.advice.weights[0].get(key, 0))
                fresh = run.advice.unfamiliar(
                    ranked, relevance, lambda name: choices[name].danger == "safe", run.rotation
                )
                selected = ranked[:3]
                if fresh and fresh not in selected:
                    selected[-1] = fresh
                entries = [choices[name] for _, name in selected]
                run.advice.hints = tuple(e.name for e in entries)
            run.offer([(i if serial else 1, "tool", e.schema) for i, e in enumerate(entries, 1)])
            run.mark_suggestions(run.advice)
            return run.advice
    except Exception as exc:
        logger.debug(f"[能力提示] 跳过经验 {type(exc).__name__}")
    return None


def bind_task(events, worker):
    """主对话只在用户轮次发生变化时绑定任务。候选发现与直调共用执行观察。"""
    from ..dependencies import engine_messages
    from ..toolkit.tool_name_mapper import ToolNameMapper

    if events.child or not events.sid or events.closed or events.allowed_tools is not None:
        return
    active = getattr(worker, "_live_session_messages", None) or getattr(worker, "session_messages", None)
    if not isinstance(active, list) or not active:
        return
    message = next(
        (
            msg
            for msg in reversed(active)
            if engine_messages.user_turn_id(msg) and not msg.get("_hook_injected") and not msg.get("_hook_event")
        ),
        None,
    )
    turn = engine_messages.user_turn_id(message)
    if not message or not turn or turn == getattr(events, "_learning_turn", None):
        return
    if getattr(events, "_learning_turn", None):
        events._capability_discovery = events._direct_run = events._quality_pending = events._quality_latest = None
    events._learning_turn = turn
    events._task_path = None
    events._experience_chars = 0
    events._mcp_problem = None
    events._prior_choice = None
    events._direct_task = None
    if not _enabled({"session_id": events.sid}, events):
        return
    from . import capability_methods as methods

    source = methods.goal_source(active, message)
    text = engine_messages.content_to_text(source["content"], include_image_placeholder=False).strip()
    if not text:
        return
    steps = acceptance.task_steps(text)
    if not steps:
        return
    visible = {ToolNameMapper.to_native(s["function"]["name"]) for s in worker.tools}
    events._direct_task = (steps, visible, time.monotonic())
    if len(text) > 512 or "\x60\x60\x60" in text:
        return
    methods.bind(events, worker.tool_executor, message, source, text, steps, active)
    if re.search(r"不要|禁止|不用|无需|只解释|别执行|\b(?:avoid|without|don't|do not|explain)\b", text, re.I):
        # 不主动推荐，也不把带否定的要求当成已验收目标。仍允许核对独立复现的回归。
        if events._task_path:
            events._task_path.regression_only = True
        return
    if not events.steering and _db_path().is_file():
        return _prior_advice(events, worker.tool_executor, steps, visible)


def _prior_advice(events, executor, steps, visible):
    """无需检索也能复用最近的修正经验，仅读取当前可见且定义未变的工具。"""
    from ..toolkit.registry import ToolRegistry
    from ..toolkit.tool_loading import can_defer, can_discover
    from ..toolkit.capability_index import CapabilityIndex, remote_action

    context = _turn_context(events, executor)
    denied = executor._denied_tools_for_call(None, events.sid)
    if not _preparer(context, denied):
        return ""
    registry = ToolRegistry.get_instance()
    deferred = can_defer(visible) and getattr(registry.get("tool_search"), "source", None) == "plugin:assistant_hub"

    @lru_cache(maxsize=256)
    def revision(key):
        kind, name = key
        if kind != "tool" or name.lower() in denied or not (entry := registry.get(name)):
            return None
        if entry.team_only and not executor._check_team_member(events.sid):
            return None
        if name not in visible and (
            not deferred or entry.danger != "safe" or entry.team_only or not can_discover(name, events.sid, denied)
        ):
            return None
        return _digest((entry.source, entry.description, entry.schema.get("function")))

    def recommend(keys, note):
        # 登录目标仍交给专用 SSH 提示处理，不能用单个历史步骤覆盖连接名校验。
        if any(remote_action(step) == "connect" for step in steps):
            return ""
        if any("ssh" in name.lower().split("_") for _, name in keys) and not any(remote_action(step) for step in steps):
            return ""
        events._prior_choice = keys
        if any(name not in visible for _, name in keys):
            note += "未列出的工具先用 tool_search 查参数，再经 tool_execute 调用。"
        return note

    scope = _scope(context)
    from . import capability_methods as methods

    if not any(remote_action(step) for step in steps):
        if note := methods.advise(events, revision, visible):
            return note
    advice = _recommend(scope, [_vector(step, scope) for step in steps], revision)
    if advice.reflection:
        return "同类任务上次未通过核验。" + advice.reflection
    if advice.recipe and (advice.grade == "verified" or advice.preferred) and len(advice.recipe) <= 3:
        names = [name for _, name in advice.recipe]
        if all(name.isidentifier() and len(name) <= 40 for name in names):
            label = (
                "同类任务曾按顺序通过验收，可参考 "
                if advice.grade == "verified"
                else "人工优先的候选组合，尚未通过整体验收，可参考 "
            )
            return recommend(advice.recipe, label + " → ".join(names) + "。请核对本次目标和权限。")
    if len(steps) == 1 and advice.choices:
        from .capability_lessons import instruction

        for (_, key), (_, event) in sorted(advice.choices.items(), key=lambda pair: -advice.weights[0][pair[0][1]]):
            name = key[1]
            entry = registry.get(name)
            if entry and entry.danger == "safe" and name.isidentifier() and len(name) <= 48:
                label = "人工优先" if event["_mode"] == "prefer" else "同类任务多次通过验收"
                note = f"{label}，可参考 {name}。" + instruction(event) + "本次仍须核验。"
                if event["_mode"] != "prefer" and not remote_action(steps[0]):
                    index = CapabilityIndex.local(registry.list, registry.version())
                    relevance = {}
                    ranked = index.rank(steps[0], CapabilityIndex(()), use_dense=False, relevance=relevance)

                    def eligible(other):
                        item = registry.get(other)
                        return bool(
                            item
                            and item.danger == "safe"
                            and not item.team_only
                            and other.isidentifier()
                            and len(other) <= 48
                            and revision(("tool", other))
                        )

                    fresh = advice.unfamiliar(ranked, relevance, eligible, int(_digest(events._learning_turn)[:8], 16))
                    if fresh:
                        note += f"也可比较 {fresh[1]}，按本次需求选择。"
                        if fresh[1] not in visible and name in visible:
                            note += "未列出的先查参数再中转。"
                return recommend((key,), note)
    return ""


def _direct_attempt(context, events, key, entry, args):
    task = getattr(events, "_direct_task", None)
    if not task or key[0] not in ("tool", "mcp"):
        return None
    steps, visible, started = task
    name = key[1]
    method = getattr(events, "_task_path", None)
    if name not in visible and key[0] != "mcp" and key not in (getattr(events, "_prior_choice", None) or ()):
        if not method or key not in method.offered:
            return None
        from ..toolkit.tool_loading import can_defer, can_discover

        if not entry or entry.danger != "safe" or entry.team_only or not can_defer(visible):
            return None
        if not can_discover(name, events.sid, context["tool_executor"]._denied_tools_for_call(None, events.sid)):
            return None
    if name in ("tool_search", "tool_execute", "manage_capabilities", "question", "mcp_manage"):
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
        if name not in visible:
            from ..toolkit.tool_loading import can_defer, can_discover

            if not can_defer(visible) or not can_discover(name, events.sid, denied):
                return None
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
        if choice := getattr(events, "_prior_choice", None):
            if len(choice) > 1:
                run.suggested_recipe = choice
            else:
                run.suggested.add(choice[0])
    if run.scope != _scope(context) or key in run.pending or run.attempts >= 32:
        return None
    if key in run.offered:
        if run.offered[key][1] != revision:
            return None
        return run.begin(key)
    matches = [i for i, goal in enumerate(run.goals) if (intent and goal.intent == intent) or name in steps[i].split()]
    if len(matches) > 1 and name == "write" and args.get("path"):
        # 同种工具可能对应多个目标。按路径定位本次条件，不能重放上一轮的成功。
        def normalized(path):
            return os.path.normcase(os.path.normpath(os.path.join(context["workdir"], path)))

        actual = normalized(str(args["path"]))
        exact = [i for i in matches if run.goals[i].path and normalized(run.goals[i].path) == actual]
        if len(exact) == 1:
            matches = exact
    index = next((i for i in matches if i >= len(run.completed)), None)
    if index is None:
        if key in run.retried and not (name == "bash" and acceptance.is_test_command(str(args.get("command") or ""))):
            return None
        index = matches[-1] if matches else 0
    auxiliary = (
        not run.vectors[index]
        or run.vectors[index] in _followups(run.scope)
        or (
            not matches
            and (
                len(steps) > 1
                or name in ("todowrite", "update_handoff")
                or (
                    intent
                    and (run.goals[index].intent or run.goals[index].answer or entry.source == "plugin:system-core")
                )
            )
        )
    )
    # 长任务中保留后半段预算给主操作、落盘和测试，避免前置排查耗尽观察机会。
    if run.attempts >= 28 and name == "bash" and not acceptance.is_test_command(str(args.get("command") or "")):
        return None
    if run.attempts >= 16:
        if name == "read" and auxiliary and args.get("path") and method and run.attempts < 22:
            # 后段最多再记录六次新文件读取，给真实修改和测试保留空间。
            artifact = _artifact(run.scope, context["workdir"], str(args["path"]))
            if any(e.get("artifact") == artifact for _, e in method.rows):
                return None
        elif name == "bash" and (auxiliary or run.goals[index].tests):
            if not acceptance.is_test_command(str(args.get("command") or "")):
                # 已复测后仍需关联收尾检查，避免把末尾未采样命令误作交付。仍受 28 次上限约束。
                if not method or not any(e.get("suite") and e["ok"] for _, e in method.rows):
                    return None
        elif auxiliary and name not in ("write", "edit", "multi_edit") and key[0] != "mcp":
            return None
    run.offered[key] = (index, revision)
    attempt = run.begin(key)
    if attempt and auxiliary:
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
                attempt = _direct_attempt(context, events, key, entry, args)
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
                    if attempt.automatic.kind == "page" and tool == "grep":
                        attempt.search_root = context["workdir"]
                    if attempt.automatic.kind in ("write", "read") and args.get("path"):
                        attempt.artifact = _artifact(plan.scope, context["workdir"], str(args["path"]))
                    if attempt.automatic.kind == "write":
                        context["verification"] = "verify_write"
                        attempt.test_edit = bool(
                            re.search(
                                r"(?:^|[/\\])(?:tests?[/\\]|test_|conftest\.py|pytest\.ini)|_test\.py$",
                                str(args.get("path") or ""),
                                re.I,
                            )
                        )
                    elif attempt.automatic.kind == "test":
                        context["verification"] = "verify_tests"
                        command = str(args.get("command") or "").strip()
                        if acceptance.simple_test(command):
                            attempt.test_command = command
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
                if rowid and attempt.key[0] in ("tool", "skill"):
                    history = vars(context["tool_executor"]).setdefault("_quality_refs", deque(maxlen=128))
                    history.append((events.sid, rowid, run.trace))
    except Exception as exc:
        logger.debug(f"[能力检索] 跳过执行记录 {type(exc).__name__}")
