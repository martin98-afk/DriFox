"""根据实际执行结果、预设条件和最终回复自动核验交付。"""

from __future__ import annotations

import re
import sqlite3
import time
from contextlib import closing

import orjson
from loguru import logger

from app.core.conversation.message_content import user_turn_id
from app.core.services import capability_learning as learning
from app.utils.config import Settings

REASONS = {
    "mcp_detour": "连续几次本地排查后仍未确认目标应用就绪。回到用户原任务，复查应用状态。若需额外改装环境，先说明阻塞点并征得同意。",
    "mcp_unavailable": "MCP 服务有响应，目标应用未连通。核对应用是否启动、插件是否启用，复查状态。未经授权不要改装插件。",
    "tests_failed": "测试摘要仍有失败。定位失败用例，修正后重跑，检查是否掩盖了非零退出码。",
    "tests_empty": "没有实际运行测试。检查用例路径、筛选条件和测试发现配置。",
    "write_mismatch": "写入后回读与预期不一致。先重新读取目标，核对并发修改及差异。",
    "wrong_target": "写入路径与目标不符。先核对目标路径和已产生的更改。",
    "no_image": "未取到图像数据。核对路径、文件格式和真实内容。",
    "partial": "存在失败子调用或结果被截断。检查缺项，只补查缺失部分。",
    "omitted": "上次已取得所需字段，但回复中未找到原值。交付前对照工具结果核实关键值，避免遗漏或抄错。",
    "mismatch": "上次调用成功但验收未通过，检查输入及缺项，换候选后重新核验。",
    "no_evidence": "上次缺少可核验的输出，优先使用能提供直接证据的候选。",
    "error": "上次调用失败，核对输入或换用其他候选。",
}

FAILURES = frozenset(REASONS) - {"error", "omitted", "mcp_detour"}


def parse_checks(checks, size):
    """每步最多一个条件。只保存在当轮内存，不接受模型上报通过标记。"""
    if checks is None:
        return [None] * size
    if not isinstance(checks, list) or len(checks) != size:
        raise ValueError("checks 须与拆分后的步骤一一对应，无条件填空字符串。")
    parsed = []
    for value in checks:
        if not isinstance(value, str) or len(value) > 160:
            raise ValueError("每个验收条件须为不超过 160 字符的字符串。")
        if value == "":
            parsed.append(None)
        elif value in ("exit_zero", "written"):
            parsed.append((value, None, None))
        elif value.startswith("contains:") and value[9:].strip():
            parsed.append(("contains", None, value[9:]))
        elif value.startswith("answer:/") and value[8:].strip():
            parsed.append(("answer", value[7:], None))
        elif value.startswith("json:/") and "=" in value:
            path, raw = value[5:].split("=", 1)
            try:
                expected = orjson.loads(raw)
                if isinstance(expected, (list, dict)):
                    raise ValueError
            except ValueError:
                raise ValueError('JSON 条件需使用标量，如 json:/status="ready"。') from None
            parsed.append(("json", path, expected))
        else:
            raise ValueError("仅支持 contains:文本、json:/路径=值、answer:/路径、exit_zero、written。")
    return parsed


def _included(response, value):
    """核对原值。防止将 42 与 142、-42、42.5 或编号片段混为一谈。"""
    if isinstance(value, (int, float)):
        return re.search(r"(?<![\d.\-−])(?<!\d,)" + re.escape(str(value)) + r"(?!\d|[.,]\d)", response) is not None
    return re.search(r"(?<![A-Za-z0-9_])" + re.escape(value) + r"(?![A-Za-z0-9_])", response) is not None


def evaluate(check, key, result, answers):
    if not result or not result.success:
        return "error"
    if not check:
        return "unchecked"
    kind, path, expected = check
    data = getattr(result, "data", None)
    content = getattr(result, "content", None)
    if key[0] == "agent":
        return "no_evidence"
    if kind == "exit_zero":
        if key != ("tool", "bash") or not isinstance(data, dict) or type(data.get("exit_code")) is not int:
            return "no_evidence"
        passed = data["exit_code"] == 0
    elif kind == "written":
        if key != ("tool", "write") or not isinstance(data, dict) or type(data.get("write_verified")) is not bool:
            return "no_evidence"
        passed = data["write_verified"]
    elif kind == "contains":
        if not isinstance(content, str):
            return "no_evidence"
        passed = expected in content
    else:
        # 只检查工具对模型公开的输出，不将隐藏结构化字段作为查询接口。
        obj = content
        if isinstance(content, str):
            if len(content) > 1_000_000:
                return "no_evidence"
            try:
                obj = orjson.loads(content)
            except ValueError:
                return "no_evidence"
        for part in path.split("/")[1:]:
            field = part.replace("~1", "/").replace("~0", "~")
            if isinstance(obj, dict) and field in obj:
                obj = obj[field]
            elif isinstance(obj, list) and field.isdecimal() and int(field) < len(obj):
                obj = obj[int(field)]
            else:
                return "mismatch"
        if kind == "answer":
            if type(obj) not in (str, int, float) or not str(obj).strip() or len(str(obj)) > 160:
                return "no_evidence"
            # 仅在本轮内存保留，决不放进持久化的 item 或纠错提示。
            answers.append(obj)
            return "verified"
        passed = type(obj) is type(expected) and obj == expected
    return "verified" if passed else "mismatch"


def negative(event):
    if event.get("answer") == "omitted":
        return "omitted"
    if event.get("check") in FAILURES:
        return event["check"]
    return "" if event["ok"] else "error"


def operation_recovered(event, observations):
    """相同路径的新操作证据可消除旧操作错误，不能消除任务目标或交付不符。"""
    if event.get("check") == "observed" and event.get("criterion"):
        observations.add(event["criterion"])
    return {
        "write_mismatch": "write",
        "tests_failed": "test",
        "tests_empty": "test",
        "no_image": "image",
        "mcp_unavailable": "mcp_status",
    }.get(negative(event)) in observations


def evidence(event):
    """仅采信执行和验收证据，忽略旧版本保存的评分。"""
    if negative(event):
        return "negative"
    if event.get("delivered") and event.get("complete"):
        return "verified"
    return "execution"


def _enabled():
    return Settings.get_instance().ai_capability_management.value is True


def _link(messages, turn, call_hash):
    """定位用户轮次和实际工具调用。重试、分支、缺失或重复标识都不得猜测目标。"""
    active = found = seen = False
    for message in messages:
        if current := user_turn_id(message):
            active = current == turn
            if active and seen:
                return False
            seen |= active
        elif active and message.get("role") == "tool" and message.get("tool_call_id"):
            if learning._digest(message["tool_call_id"]) == call_hash:
                if found:
                    return False
                found = True
    return found


def deliver(events, messages, response):
    """仅在正常交付最终回复时调用。错误、取消、中间输出、工具要求提前停止均不走此路径。"""
    if events.closed or not isinstance(response, str) or not response.strip():
        return
    _mark_delivery(events, messages, response)
    if getattr(events, "_task_path", None):
        try:
            from app.core.services.capability_methods import seal

            seal(events, messages)
        except Exception as exc:
            logger.debug(f"[能力验收] 跳过方法归纳 {type(exc).__name__}")


def _mark_delivery(events, messages, response):
    run = getattr(events, "_quality_latest", None)
    if not run or not run.last:
        return
    try:
        if not _enabled() or events.closed:
            return
        turn = next((user_turn_id(m) for m in reversed(messages) if user_turn_id(m)), None)
        if turn != getattr(events, "_learning_turn", turn):
            return
        rowid, trace, call_hash = run.last
        if not turn or not call_hash or not _link(messages, turn, call_hash):
            return
        with learning._LOCK, closing(sqlite3.connect(learning._db_path(), timeout=0.2)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT sample FROM observations WHERE id=? AND scope=?", (rowid, run.scope)).fetchone()
            if not row:
                return
            sample = orjson.loads(row[0])
            if sample.get("trace") != trace or sample.get("delivered"):
                return
            if run.answers and len(run.completed) == len(run.vectors) and "complete" in sample:
                included = all(_included(response, value) for value in run.answers)
                sample["answer"] = "included" if included else "omitted"
                sample["complete"] = sample["complete"] and included
            sample["delivered"] = True
            db.execute("UPDATE observations SET sample=? WHERE id=?", (orjson.dumps(sample), rowid))
    except Exception as exc:
        logger.debug(f"[能力验收] 忽略未能关联的交付 {type(exc).__name__}")


def disputed_for_review(executor, sid):
    """会话内推荐常用项时，排除最近执行或验收失败、尚未通过复核的能力。"""
    history = getattr(executor, "_quality_refs", None)
    if not sid or not history:
        return set()
    refs = {rowid: trace for session, rowid, trace in history.copy() if session == sid}
    if not refs or not learning._db_path().is_file():
        return set()
    latest = {}
    observed = {}
    try:
        with closing(sqlite3.connect(learning._db_path(), timeout=0.1)) as db:
            excluded = learning.excluded_traces(db)
            slots = ",".join("?" for _ in refs)
            rows = db.execute(
                f"SELECT id,sample FROM observations WHERE id IN ({slots}) AND stamp>=? ORDER BY id DESC",
                (*refs, time.time() - 30 * learning._DAY),
            )
            for rowid, raw in rows:
                sample = orjson.loads(raw)
                if sample.get("trace") != refs[rowid] or refs[rowid] in excluded:
                    continue
                grade = evidence(sample)
                key = ":".join(sample["key"])
                proofs = observed.setdefault((key, sample["trace"], sample.get("step")), set())
                if not operation_recovered(sample, proofs) and grade != "execution":
                    latest.setdefault(key, grade)
    except sqlite3.Error, ValueError, KeyError:
        return set()
    return {key for key, grade in latest.items() if grade == "negative"}


def request_correction(events, trace, step, reason):
    """每轮至多两条，每个问题只提示一次。不插入用户原文或结果数据。"""
    if len(getattr(events, "_quality_sent", ())) >= 2:
        return
    events._quality_pending = (trace, step, reason)


def clear_correction(events, trace, step):
    pending = getattr(events, "_quality_pending", None)
    if pending and pending[:2] == (trace, step):
        events._quality_pending = None


def take_correction(events):
    pending = getattr(events, "_quality_pending", None)
    events._quality_pending = None
    if not pending or events.closed or not _enabled():
        return ""
    trace, step, reason = pending
    runs = (getattr(events, "_direct_run", None), getattr(events, "_capability_discovery", None))
    run = next((r for r in runs if r and r.trace == trace), None)
    if not run:
        return ""
    if reason == "verified":
        if getattr(events, "_quality_confirmed", False):
            return ""
        events._quality_confirmed = True
        if run.answers:
            return "交付前核对用户要求和工具结果，答复中按原样给出用户要求且允许披露的字段值。"
        return "各步预设条件已通过。交付前对照用户原始要求检查遗漏。"
    sent = vars(events).setdefault("_quality_sent", set())
    issue = (step, reason)
    if issue in sent or len(sent) >= 2:
        return ""
    sent.add(issue)
    return f"第 {step + 1} 步：{REASONS[reason]}不要重复有副作用的操作。仍无法核验时说明缺口，不要宣称完成。"
