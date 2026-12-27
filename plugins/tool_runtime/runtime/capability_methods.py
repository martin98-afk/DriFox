"""任务级方法。只从本地操作证据归纳，所有可回送的文案均来自宿主。"""

from __future__ import annotations

import re
import sqlite3
import time
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass, field
from uuid import uuid4

import orjson

from ..dependencies import engine_messages
from . import capability_learning as learning
from . import capability_lessons as lessons
from . import capability_quality as quality

_NEXT = re.compile(
    r"(?:请)?(?:继续(?:吧|执行|进行|优化|改进|修复|处理|上次的任务|上一个任务)?|接着(?:来|做|执行)?|可以|好[的吧]?|同意|确认|按你说的做|"
    r"continue|go ahead|yes|ok)[。！!. ]*",
    re.I,
)
_TITLES = {
    "repair": "修复故障并复测",
    "change": "修改代码并检查结果",
    "test": "排查测试失败",
    "write": "写入文件并核对内容",
    "answer": "提取并交付指定字段",
    "task": "组合工具完成任务",
    "patch": "读取文件并修改后回读",
    "locate": "搜索代码并读取相关文件",
}
_ACTIONS = {
    "read": "读取目标内容",
    "image": "核对图像",
    "page": "查找相关位置",
    "write": "修改并回读文件",
    "test": "运行测试并检查摘要",
    "answer": "对照原值交付",
    "mcp_status": "检查应用连接",
}
# 只保留封闭类别。不能把项目名、错误原文或模型生成的指令带入另一轮。
_SUBJECTS = {
    "滚动与定位": r"滚动|自动跟随|scroll",
    "插件启动": r"插件.{0,8}(?:启动|加载)|启动.{0,8}插件|plugin startup",
    "工具检索": r"工具.{0,8}(?:检索|推荐|搜索|加载)|能力检索|tool search",
    "数据库": r"数据库|sqlite|\bdatabase\b",
    "界面渲染": r"渲染|界面|布局|render|layout",
    "MCP 连接": r"\bmcp\b",
    "文件处理": r"文件|\bfile\b",
}
_CAUSES = {
    "import": (r"ModuleNotFoundError:|ImportError:", "模块导入失败，先核对解释器和依赖。"),
    "syntax": (r"(?:Syntax|Indentation)Error:", "解析失败，先修正语法或缩进。"),
    "missing": (
        r"FileNotFoundError:|File not found:|No such file or directory",
        "目标文件缺失，先核对工作目录和相对路径。",
    ),
    "permission": (r"PermissionError:|Permission denied", "访问被拒绝，先确认权限。"),
    "timeout": (r"TimeoutError:|Command timeout after", "执行超时，先定位阻塞步骤。"),
    "assert": (r"AssertionError|\bE\s+assert\b", "测试断言失败，先比较期望值与实际值。"),
}
_LIMIT = 64


def cause(result):
    error = getattr(result, "error", "")
    if isinstance(error, str):
        return next((code for code, (pattern, _) in _CAUSES.items() if re.search(pattern, error[-8192:])), "")
    return ""


def subject(text, goals):
    if field_name := next((g.answer for g in goals if g.answer), ""):
        return field_name.lower()
    return next((label for label, pattern in _SUBJECTS.items() if re.search(pattern, text, re.I)), "")


def goal_source(messages, message):
    """只越过连续的简短确认。空输入、附件、缺失标识及中间的新要求均是边界。"""
    seen = set()
    for msg in reversed(messages[-512:]):
        if msg.get("role") != "user" or msg.get("_hook_injected") or msg.get("_hook_event"):
            continue
        turn = engine_messages.user_turn_id(msg)
        if not turn or turn in seen or len(seen) >= 8:
            break
        seen.add(turn)
        text = engine_messages.content_to_text(msg.get("content", "")).strip()
        if not text or "[图片]" in text:
            break
        if not _NEXT.fullmatch(text):
            if msg is not message and sum(engine_messages.user_turn_id(m) in seen for m in messages[-512:]) != len(seen):
                break
            return msg
    return message


def purpose(text, goals):
    if any(goal.answer for goal in goals):
        return "answer"
    if re.search(r"修复|修正|排查|解决|故障|报错|异常|崩溃|\b(?:fix|repair|debug|bug)\b", text, re.I):
        return "repair"
    if any(goal.literal for goal in goals):
        return "write"
    if re.search(r"优化|修改|新增|实现|改进|重构|增加|开发|\b(?:implement|refactor|improve|update)\b", text, re.I):
        return "change"
    if any(goal.tests for goal in goals):
        return "test"
    return "task"


def _links(messages, root_turn):
    active = None
    links = Counter()
    for msg in messages[-512:]:
        if msg.get("_hook_injected") or msg.get("_hook_event"):
            continue
        if turn := engine_messages.user_turn_id(msg):
            if turn == root_turn or active:
                active = turn
        elif active and msg.get("role") == "tool" and (cid := msg.get("tool_call_id")):
            links[learning._digest((active, cid))] += 1
    return links


@dataclass
class Task:
    scope: str
    root: str
    root_turn: str
    kind: str
    vector: dict
    unit: str = field(default_factory=lambda: uuid4().hex)
    rows: list = field(default_factory=list)
    offered: tuple = ()
    last_end: float = 0
    continued: bool = False
    method_id: str = ""
    subject: str = ""
    write_steps: int = 0
    regression_only: bool = False

    def inherit(self, messages):
        """同一会话分支上能逐条匹配的历史证据才允许参与跨轮归纳。"""
        links = _links(messages, self.root_turn)
        if not links or not learning._db_path().is_file():
            return
        with closing(sqlite3.connect(learning._db_path(), timeout=0.1)) as db:
            excluded = learning.excluded_traces(db)
            rows = db.execute(
                "SELECT id,sample FROM observations WHERE scope=? AND stamp>=? "
                "AND json_extract(CAST(sample AS TEXT),'$.root')=? ORDER BY id DESC LIMIT ?",
                (self.scope, time.time() - 30 * learning._DAY, self.root, _LIMIT),
            )
            for rowid, raw in rows:
                event = orjson.loads(raw)
                if event["trace"] in excluded or links[event["link"]] != 1:
                    continue
                if not self.rows:
                    self.unit = event["unit"]
                if self.unit == event["unit"]:
                    self.rows.append((rowid, event))
        self.rows.reverse()

    def tag(self, event, turn, call_id, start):
        event.update(root=self.root, unit=self.unit, link=learning._digest((turn, call_id)))
        if start < self.last_end:
            event["parallel"] = True
        self.last_end = time.monotonic()


def bind(events, executor, message, source, text, steps, active):
    if not text or _NEXT.fullmatch(text) or not executor:
        return
    context = learning._turn_context(events, executor)
    denied = executor._denied_tools_for_call(None, events.sid)
    if not learning._preparer(context, denied):
        return
    scope = learning._scope(context)
    turn = engine_messages.user_turn_id(source)
    vector = learning._vector(text, scope)
    if not turn or not vector:
        return
    root = learning._digest((events.sid, scope, turn, text))
    goals = [learning.acceptance.goal(step) for step in steps]
    task = Task(scope, root, turn, purpose(text, goals), vector, subject=subject(text, goals))
    if 2 <= len(goals) <= 4 and all(g.path and g.literal for g in goals):
        task.write_steps = len(goals)
    if source is not message:
        task.continued = True
        task.inherit(active)
    events._task_path = task


def _route(rows):
    """压缩重复探查，保留失败、关键操作及末次验证。忽略日程管理和普通 shell 噪声。"""
    return [
        e
        for _, e in rows
        if e.get("criterion") in _ACTIONS
        or (
            not e.get("auxiliary")
            and e["key"][1] not in ("todowrite", "update_handoff")
            and e.get("criterion") != "exit"
        )
    ]


def _fragment(events, *, legacy=False):
    """查找有操作证据的短路径。旧库只证明同组共现，不能证明同一文件。"""
    reads, hits = {}, {}
    candidate = None
    for event in events:
        if quality.negative(event):
            return None
        if event.get("parallel"):
            reads.clear()
            hits.clear()
            candidate = None
            continue
        artifact = "" if legacy else event.get("artifact")
        name = event["key"][1]
        if name == "grep" and event.get("criterion") == "page" and event["check"] == "unchecked":
            for key in [""] if legacy else event.get("hits", []):
                hits[key] = event
        if artifact is None or event["check"] != "observed":
            continue
        if name == "read" and event.get("criterion") == "read":
            reads[artifact] = event
            if artifact in hits and not candidate:
                candidate = ("locate", [hits[artifact], event])
        if name in ("write", "edit", "multi_edit") and event.get("criterion") == "write":
            if artifact in reads:
                candidate = ("patch", [reads[artifact], event])
    return candidate


def _legacy(scope, rows):
    """只读投影旧版直接调用。没有任务身份时，禁止写回、自动提示或计入已验证。"""
    events = [event for _, event in reversed(rows)]
    fragment = _fragment(events, legacy=True)
    if not fragment:
        return
    kind, selected = fragment
    route = [(e["key"], e["revision"], e["criterion"]) for e in selected]
    key = learning._digest((scope, "legacy", kind, route))
    return dict(
        kind=kind,
        subject="",
        method_id=key,
        features=learning._vector(_TITLES[kind], scope),
        route=route,
        proof="",
        issue="",
        reason="",
        cause="",
        switched=False,
        reused=False,
        continued=False,
        legacy=True,
        traces=[events[0]["trace"]],
        members=[k for k, _ in lessons.paths(scope, selected)],
    )


def _regression(events, writes):
    """单独验证失败、产品修改及复测，不用最后一次不相关的检查替代复测。"""
    if not writes:
        return
    edit = writes[-1]
    failures = [i for i, e in enumerate(events) if e["check"] == "tests_failed"]
    if not failures or failures[-1] >= edit:
        return
    # 允许在第一次复现前添加测试，之后不能再修改基线。未解决的写入错误也不能跳过。
    test_files = {path for i in failures for path in events[i].get("test_files", ())}
    recovered = set()
    for e in reversed(events[failures[0] :]):
        if e.get("test_edit") or (e["criterion"] == "write" and e.get("artifact") in test_files):
            return
        if e["criterion"] == "write" and e.get("artifact") and e["check"] in ("observed", "verified"):
            recovered.add(e["artifact"])
        elif quality.negative(e) and e["check"] != "tests_failed":
            if e["criterion"] != "write" or e.get("artifact") not in recovered:
                return

    def covers(passed, failed):
        if not failed.get("suite") or failed["revision"] != passed["revision"]:
            return False
        if failed["suite"] == passed["suite"]:
            return True
        targets = failed.get("test_targets")
        return bool(targets) and set(targets).issubset(passed.get("test_targets", ()))

    for passed in reversed(events[edit + 1 :]):
        if passed.get("suite") and passed["check"] in ("observed", "verified"):
            if all(covers(passed, events[i]) for i in failures):
                return events[failures[-1]], passed


def _distill(task, rows):
    events = _route(rows)
    if not events:
        return
    # 并行探查的完成顺序不能构成因果证据。可独立采信后续串行操作。
    boundary = max((i + 1 for i, e in enumerate(events) if e.get("parallel")), default=0)
    if boundary:
        if any(quality.negative(e) or e["criterion"] not in ("read", "image", "page", "") for e in events[:boundary]):
            return
        events = events[boundary:]
        if not events:
            return
    if not task.method_id and not task.write_steps and len({tuple(e["key"]) for e in events}) < 2:
        return
    last = events[-1]
    issue = quality.negative(last)
    proof = quality.evidence(last) == "verified" and last.get("automatic_proof")
    failures = [e for e in events if quality.negative(e)]
    failed = failures[-1] if failures else None
    writes = [i for i, e in enumerate(events) if e["criterion"] == "write" and e["check"] in ("observed", "verified")]
    # 分步写入只采信本任务内自动回读过的不同文件。跨轮不重新访问用户文件。
    batch = bool(
        task.write_steps
        and last.get("delivered")
        and last["criterion"] == "write"
        and [events[i]["step"] for i in writes] == list(range(task.write_steps))
        and all(events[i].get("automatic_proof") and events[i]["origin"] == "direct" for i in writes)
        and len({events[i].get("artifact") for i in writes}) == task.write_steps
    )
    if task.write_steps:
        proof = batch
    suite = last.get("suite")
    regression = _regression(events, writes) if not task.write_steps else None
    if task.regression_only and not regression:
        return
    for _, tail in reversed(rows):
        if tail is last:
            break
        # 普通辅助命令不能证明整体验收，也不撤销已经独立核对的回归场景。
        if quality.negative(tail) and not (regression and tail.get("auxiliary") and tail["criterion"] == "exit"):
            return
    if task.kind in ("repair", "change") or (suite and failed and not regression):
        proof = False
    if not regression and not proof and failed and failed is not last and failed["key"] == last["key"]:
        observed = set()
        quality.operation_recovered(last, observed)
        if quality.operation_recovered(failed, observed):
            failed = None
    if not issue and not regression and not proof and failed:
        issue = quality.negative(failed)
    fragment = None
    action = ""
    if not (issue or regression or proof):
        if task.kind in ("task", "change", "repair") and not task.write_steps:
            fragment = _fragment(events)
            if fragment and fragment[0] == "locate" and writes:
                fragment = None
        if not fragment and (not writes or task.kind not in ("repair", "change")):
            return
    if fragment:
        action, selected = fragment
        if (
            action == "patch"
            and suite
            and last["check"] in ("observed", "verified")
            and not any(e.get("test_edit") for e in events)
        ):
            action = "tested"
            selected.append(last)
    elif batch:
        selected = [events[i] for i in writes]
    elif regression:
        failed, retest = regression
        edit = events[writes[-1]]
        selected = [failed]
        for prior in reversed(events[: writes[-1]]):
            if prior is failed:
                break
            if (
                prior.get("artifact")
                and prior["artifact"] == edit.get("artifact")
                and prior["check"] == "observed"
                and prior["criterion"] == "read"
            ):
                selected.append(prior)
                break
        selected.extend((edit, retest))
    else:
        selected = []
        for e in reversed(events):
            if e is not last and quality.negative(e):
                continue
            if not any(prev["key"] == e["key"] for prev in selected):
                selected.append(e)
            if len(selected) == 4:
                break
        selected.reverse()
    if not selected or (len(selected) == 1 and not failed and not task.method_id):
        return
    route = [(e["key"], e["revision"], e["criterion"]) for e in selected]
    reason = quality.negative(failed) if failed else ""
    return dict(
        kind=task.kind,
        action=action,
        subject=task.subject,
        method_id=task.method_id or learning._digest((task.scope, "method", task.kind, task.vector)),
        features=task.vector,
        cause=failed.get("cause", "") if failed else "",
        route=route,
        proof="regression" if regression else "batch" if batch else "target" if proof else "",
        reason=reason,
        issue=issue,
        switched=bool(failed and failed["key"] != last["key"] and proof and failed["criterion"] == last["criterion"]),
        members=list({lesson for lesson, _ in lessons.paths(task.scope, events)}),
        reused=bool(task.offered and task.offered == tuple(tuple(e["key"]) for e in selected)),
        traces=list(dict.fromkeys(e["trace"] for e in events)),
        continued=task.continued,
    )


def _linked_regression(rows, messages, admin):
    """复现后若丢失了可能改变结果的调用，不能单凭剩余采样推断修复。"""
    from ..toolkit.registry import ToolRegistry

    first = next(e["link"] for _, e in rows if e["check"] == "tests_failed")
    tracked = {e["link"] for _, e in rows}
    turn = None
    started = False
    for msg in messages[-512:]:
        if msg.get("_hook_injected") or msg.get("_hook_event"):
            continue
        if current := engine_messages.user_turn_id(msg):
            turn = current
        elif turn and msg.get("role") == "tool":
            link = learning._digest((turn, msg.get("tool_call_id")))
            started |= link == first
            if not started or link in tracked or msg.get("name") in (*admin, "memory_write"):
                continue
            entry = ToolRegistry.get_instance().get(msg.get("name") or "")
            if not entry or entry.source != "plugin:system-core" or entry.danger != "safe":
                return False
    return started


def seal(events, messages):
    """只在正常交付后归纳。重新核对数据库里的最终状态，避免复用已排除或已过期的证据。"""
    task = getattr(events, "_task_path", None)
    if not task or not task.rows or not quality._enabled() or events.closed:
        return
    if len(task.rows) == 1 and not task.method_id:
        return
    turn = next(
        (
            engine_messages.user_turn_id(m)
            for m in reversed(messages)
            if engine_messages.user_turn_id(m) and not m.get("_hook_injected") and not m.get("_hook_event")
        ),
        None,
    )
    if turn != events._learning_turn:
        return
    links = _links(messages, task.root_turn)
    rowid, tail = task.rows[-1]
    if links[tail["link"]] != 1:
        return
    admin = ("todowrite", "update_handoff")
    last_tool = next(
        (
            m
            for m in reversed(messages)
            if m.get("role") == "tool" and (tail["key"][1] in admin or m.get("name") not in admin)
        ),
        {},
    )
    trailing = tail["link"] != learning._digest((turn, last_tool.get("tool_call_id")))
    if trailing and not any(
        m.get("role") == "tool" and tail["link"] == learning._digest((turn, m.get("tool_call_id"))) for m in messages
    ):
        return
    ids = {i: e["link"] for i, e in task.rows[-_LIMIT:]}
    with learning._LOCK, closing(sqlite3.connect(learning._db_path(), timeout=0.2)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        excluded = learning.excluded_traces(db)
        slots = ",".join("?" for _ in ids)
        rows = []
        for i, raw in db.execute(
            f"SELECT id,sample FROM observations WHERE id IN ({slots}) AND scope=? AND stamp>=? ORDER BY id",
            (*ids, task.scope, time.time() - 30 * learning._DAY),
        ):
            e = orjson.loads(raw)
            if e.get("unit") != task.unit or e.get("link") != ids[i] or links[ids[i]] != 1 or e["trace"] in excluded:
                return
            rows.append((i, e))
        if len(rows) != len(ids) or rows[-1][0] != rowid or rows[-1][1].get("method"):
            return
        method = _distill(task, rows)
        if method and method["proof"] == "regression":
            if not _linked_regression(rows, messages, admin):
                return
        elif trailing and method and method.get("action") not in ("patch", "locate"):
            return
        if method:
            sample = rows[-1][1]
            sample["method"] = method
            db.execute("UPDATE observations SET sample=? WHERE id=?", (orjson.dumps(sample), rowid))


def groups(scope, rows, excluded):
    """按目标归并修订，续轮只计一次。倒序返回，新的明确失败能够冻结旧做法。"""
    by_goal = defaultdict(list)
    seen = set()
    legacy = defaultdict(list)
    for stamp, event in rows:
        if (
            not event.get("unit")
            and not event.get("evidence_version")
            and event.get("origin") == "direct"
            and event["trace"] not in excluded
        ):
            legacy[event["trace"]].append((stamp, event))
        item = event.get("method")
        if not item or event["unit"] in seen or excluded.intersection(item["traces"]):
            continue
        seen.add(event["unit"])
        key = item["method_id"]
        by_goal[key].append((stamp, item))
    for group in legacy.values():
        if item := _legacy(scope, group):
            by_goal[item["method_id"]].append((group[0][0], item))
    return by_goal


def current(history):
    return next((item for _, item in history if item["issue"] or item["proof"]), history[0][1])


def rule(item):
    hint = _CAUSES.get(item["cause"], ("", ""))[1]
    if item["issue"]:
        return hint or quality.REASONS[item["issue"]]
    action = item.get("action") or item["kind"]
    if action == "locate":
        return "先搜索关键字，再读取命中文件的上下文，核对是否为目标位置。"
    if action in ("patch", "tested"):
        return "先读取目标文件，修改后回读核对内容。" + ("再运行测试并检查摘要。" if action == "tested" else "")
    if item["proof"] == "batch":
        return "按目标文件分别核对路径与内容，每次写入后回读，交付前逐项检查遗漏。"
    if item["proof"] == "regression":
        read = "读取要修改的文件，" if len(item["route"]) == 4 else ""
        change = {"edit": "定点替换", "multi_edit": "批量替换"}.get(item["route"][-2][0][1], "修改")
        return (
            hint + f"先用原测试复现失败，{read}{change}后回读文件，再用相同参数复测全部原目标，核对退出码和测试摘要。"
        )
    if item["switched"]:
        return "原工具未满足条件，改用另一工具后通过核验。" + _ACTIONS.get(item["route"][-1][2], "复核结果") + "。"
    steps = list(dict.fromkeys(_ACTIONS.get(kind, "核对返回结果") for _, _, kind in item["route"]))
    return " → ".join(steps) + "。"


def title(item):
    name = item.get("action") or item["kind"]
    return (item["subject"] + " · " if item["subject"] else "") + (
        "修改文件后回读并测试" if name == "tested" else _TITLES[name]
    )


def available(item, revision):
    return all(
        k[0] == "tool" and k[1].isidentifier() and len(k[1]) <= 40 and revision(tuple(k)) == rev
        for k, rev, _ in item["route"]
    )


def card(scope, key, history, mode) -> dict:
    item = current(history)
    good = sum(bool(m["proof"]) for _, m in history)
    failed = sum(bool(m["issue"]) for _, m in history)
    stage = "待修正" if item["issue"] else "已验证" if item["proof"] else "待验证"
    proof = {
        "regression": "同一测试由失败转为通过，仅验证该回归场景。",
        "target": "预设条件通过并已交付。",
        "batch": "各文件已在写入时分别回读，未重新检查之后的变化。",
    }
    effect = proof.get(item["proof"], "暂无完整验证，自动模式不会推荐这条路径。")
    if item.get("legacy"):
        evidence = "读取和写入回读有记录" if item["kind"] == "patch" else "检索后读到了内容"
        effect = f"旧记录中{evidence}，无法确认目标文件一致或任务完成。"
    elif action := item.get("action"):
        effect = {
            "locate": "读取了搜索命中的同一文件，定位结论仍需核对。",
            "patch": "同一文件修改后已回读，功能效果尚未验证。",
            "tested": "同一文件已回读，测试通过。缺少原始失败或覆盖证据。",
        }[action]
    if item["issue"] and good:
        effect = "新失败已暂停旧做法，等待复核。"
    if mode == "pause":
        effect = "已暂停复用。" + effect
    return dict(
        id=key,
        title=title(item),
        method=True,
        operation=bool(item.get("action")),
        scope=scope[:8],
        mode=mode,
        tools=[k[1] for k, _, _ in item["route"]],
        advice=rule(item),
        stage=stage,
        effect=effect,
        attempts=len(history),
        verified=good,
        failures=failed,
        reused=sum(bool(m["reused"]) for _, m in history),
        recovered=sum(bool(m["reason"] and m["proof"]) for _, m in history),
        reason=quality.REASONS.get(item["reason"], "") if not item["issue"] else "",
        evolution=[
            ("跨轮" if m["continued"] else "") + ("未通过" if m["issue"] else "通过" if m["proof"] else "待验证")
            for _, m in reversed(history[:4])
        ],
        date=time.strftime("%m-%d %H:%M", time.localtime(history[0][0])),
    )


def reference(lesson, trials):
    item = current(trials)
    return learning._digest((lesson, trials[0][0], item["route"], item["proof"], item["issue"]))[:16]


def advise(events, revision, visible, *, compact=False):
    task = getattr(events, "_task_path", None)
    if not task:
        return ""
    with closing(sqlite3.connect(learning._db_path(), timeout=0.1)) as db:
        settings = lessons.modes(db, task.scope)
        excluded = learning.excluded_traces(db)
        rows = db.execute(
            "SELECT stamp,sample FROM observations WHERE scope=? AND stamp>=? "
            "AND json_type(CAST(sample AS TEXT),'$.method')='object' ORDER BY id DESC LIMIT 128",
            (task.scope, time.time() - 30 * learning._DAY),
        )
        history = groups(task.scope, ((t, orjson.loads(raw)) for t, raw in rows), excluded)
    best = None
    for lesson, trials in history.items():
        item = current(trials)
        mode = settings.get(lesson, "auto")
        if item["kind"] != task.kind or item["subject"] != task.subject:
            continue
        # 固定在最早保留的目标上，避免一串仅相邻相似的任务逐渐漂移。
        score = learning._similarity(task.vector, trials[-1][1]["features"])
        if score < 0.72:
            continue
        if mode == "pause" or any(settings.get(member) == "pause" for member in item["members"]):
            if score >= 0.999:
                task.method_id = lesson
                return ""
            continue
        if not available(item, revision):
            continue
        if not item["proof"] and not item["issue"] and mode != "prefer" and not item.get("action"):
            continue
        rank = (mode == "prefer", score, trials[0][0])
        if not best or rank > best[0]:
            best = rank, item, lesson
    if not best:
        return ""
    _, item, task.method_id = best
    if item["issue"]:
        return "同类任务上次未通过核验。" + rule(item)

    def invitation():
        if "tool_search" not in visible:
            return ""
        token = reference(task.method_id, history[task.method_id])
        grade = "已验证方法" if item["proof"] else "待验证步骤"
        return f'本项目有相似任务的{grade}，可用 tool_search(mode=experience, experience_id="{token}") 查看做法和依据。'

    if compact or (item.get("action") and settings.get(task.method_id) != "prefer"):
        return invitation()
    keys = tuple(tuple(k) for k, _, _ in item["route"])
    task.offered = keys
    label = "同类任务的已验证方法" if item["proof"] else "人工优先的未验证方法"
    names = " → ".join(name for _, name in keys)
    extra = "未列出的工具先查参数再中转。" if any(name not in visible for _, name in keys) else ""
    note = f"{label}（{names}）。{rule(item)}{extra}按本次目标和权限重新验证。"
    if item["switched"] and item["kind"] == "answer" and len(keys) == 1:
        note = f"{label}。曾改用 {names} 取得所需字段。{extra}优先单独查询，核对本次原值，缺失再换来源。"
    if len(note) > 180:
        task.offered = ()
        return invitation()
    return note
