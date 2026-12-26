"""带业务编号的插件调用。先占用编号，再发起副作用，独立查询后才确认。"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from copy import copy
from uuid import uuid4

from app.tools.result import ToolResult
from app.utils.app_paths import get_app_data_dir

_ledger_lock = threading.Lock()
_LOCK_BUDGET = 1.5


def _digest(data):
    encoded = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.blake2b(encoded.encode("utf-8"), digest_size=24).digest()


@contextmanager
def _transaction():
    path = get_app_data_dir() / "delivery-guard.sqlite3"
    path.parent.mkdir(parents=True, exist_ok=True)
    # 同进程先排队，避免多个 SQLite 连接同时抢写，反复退避造成长尾。
    # 进程间仍靠 SQLite 仲裁，两处共享等待预算。工具执行期间不持锁。
    deadline = time.monotonic() + _LOCK_BUDGET
    if not _ledger_lock.acquire(timeout=_LOCK_BUDGET):
        raise sqlite3.OperationalError("delivery ledger busy")
    try:
        remaining = max(0.0, deadline - time.monotonic())
        with closing(sqlite3.connect(path, timeout=remaining)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "CREATE TABLE IF NOT EXISTS operations("
                "id BLOB PRIMARY KEY, payload BLOB NOT NULL, generation TEXT NOT NULL, "
                "phase TEXT NOT NULL, attempts INTEGER NOT NULL, stamp INTEGER NOT NULL)"
            )
            yield db
    finally:
        _ledger_lock.release()


def _contract(entry, args, ctx):
    from app.tools.registry import ToolRegistry
    from app.tools.tool_loading import can_discover

    spec = entry.metadata["delivery_guard"]
    if not isinstance(spec, dict) or not ctx["session_id"] or not entry.source.startswith("plugin:"):
        raise ValueError
    submit = "verify" in spec
    kind, inverse = ("verify", "for") if submit else ("for", "verify")
    field = spec["key"]
    key = args[field]
    other = ToolRegistry.get_instance().get(spec[kind])
    if (
        set(spec) != {"key", kind}
        or not isinstance(key, str)
        or not key.strip()
        or key != key.strip()
        or len(key) > 128
        or not other
        or other.source != entry.source
        or (
            submit
            and (
                not other.impl
                or other.team_only
                or not can_discover(other.name, ctx["session_id"], ctx["denied_tools"])
            )
        )
        or other.metadata.get("delivery_guard") != {"key": field, inverse: entry.name}
        or (other if submit else entry).danger != "safe"
    ):
        raise ValueError
    operation = entry.name if submit else other.name
    root = os.path.normcase(os.path.realpath(ctx["workdir"]))
    identity = _digest([ctx["session_id"], root, entry.source, operation, field, key])
    return submit, key, identity, other.name


def _begin(identity, payload):
    now = int(time.time())
    with _transaction() as db:
        row = db.execute("SELECT generation,phase,payload FROM operations WHERE id=?", (identity,)).fetchone()
        if payload is None:
            return ("probe", row)
        if row and row[2] and row[2] != payload:
            return ("conflict", None)
        if row and row[1] != "retry":
            return ("duplicate", None)
        generation = uuid4().hex
        if row:
            db.execute(
                "UPDATE operations SET generation=?,phase='running',attempts=attempts+1,stamp=? WHERE id=?",
                (generation, now, identity),
            )
        else:
            db.execute("INSERT INTO operations VALUES(?,?,?,'running',1,?)", (identity, payload, generation, now))
        return ("submit", generation)


def _update(identity, generation, previous, phase):
    with _transaction() as db:
        return db.execute(
            "UPDATE operations SET phase=CASE WHEN ?='retry' AND attempts>=2 THEN 'failed' ELSE ? END, "
            "generation=?, stamp=? WHERE id=? AND generation=? AND phase=? RETURNING phase",
            (phase, phase, uuid4().hex, int(time.time()), identity, generation, previous),
        ).fetchone()


def _preflight(identity, state):
    # 查询期间若已有新提交，旧快照不能确认新操作。已经存在的外部记录也要保护。
    with _transaction() as db:
        if state == "absent":
            return not db.execute("SELECT 1 FROM operations WHERE id=?", (identity,)).fetchone()
        return (
            db.execute(
                "INSERT OR IGNORE INTO operations VALUES(?,?,?,?,0,?)",
                (identity, b"", uuid4().hex, state, int(time.time())),
            ).rowcount
            == 1
        )


def _result(original, identity, key, state, note="", *, repeat=False):
    # 工具返回对象可能复用，禁止修改插件的缓存。保留调用成败，用单独回执表达验收结论。
    result = copy(original)
    result.end_turn = False
    data = result.data if isinstance(result.data, dict) else {}
    public = (
        state
        if state in ("complete", "absent", "partial")
        else "failed"
        if state in ("failed", "conflict")
        else "pending"
    )
    result.data = {**data, "delivery": {"id": key, "state": public}}
    result._delivery_guard = (identity, state, repeat)
    if note:
        if result.success:
            result.content = note
        else:
            result.error = note
    return result


def dispatch(entry, args, ctx, invoke):
    """只包裹已通过宿主检查的实际调用。不会自行派发提交、查账或重试。"""
    try:
        submit, key, identity, other = _contract(entry, args, ctx)
        action, token = _begin(identity, _digest(args) if submit else None)
    except OSError, sqlite3.Error, KeyError, TypeError, ValueError, AttributeError:
        return ToolResult(False, error="业务编号、配对工具或去重存储不可用，未派发操作。")
    if action == "conflict":
        return _result(ToolResult(False), identity, key, "conflict", "同一业务编号的参数有冲突，未重新提交。")
    follow = f"请通过 {other} 核对原业务编号，不要更换编号或重复提交。"
    if action == "duplicate":
        return _result(
            ToolResult(False),
            identity,
            key,
            "pending",
            "同一业务已提交，本次是重复请求，未新增记录。原业务是否完成以独立查询为准。" + follow,
            repeat=True,
        )
    try:
        original = invoke()
        if not isinstance(original, ToolResult):
            original = ToolResult(True, content=str(original))
    except Exception:
        original = ToolResult(False, error="业务调用中断，尚未获得权威结果。")
    if submit:
        try:
            _update(identity, token, "running", "sent" if original.success else "uncertain")
        except OSError, sqlite3.Error:
            # 占位已提交；结果保存失败也不能再次发送。
            pass
        note = "已发出请求，尚未核验。" if original.success else "提交结果未知。"
        return _result(original, identity, key, "pending", note + follow)
    data = original.data if isinstance(original.data, dict) else {}
    receipt = data.get("delivery")
    if original.success is not True or not isinstance(receipt, dict) or receipt.get("id") != key:
        return _result(original, identity, key, "invalid", "未获得同一业务编号的有效查询结果。")
    state = receipt.get("state")
    if state not in ("complete", "absent", "pending", "failed", "partial"):
        return _result(original, identity, key, "invalid", "业务状态无法核实。")
    if not token:
        try:
            current = _preflight(identity, state)
        except OSError, sqlite3.Error:
            current = False
        if not current:
            return _result(original, identity, key, "invalid", "预查期间状态有变化，请重新查账。")
        # 提交前的预查不能替代提交后的核对，也不阻止初次提交。
        if state == "absent":
            note = (
                "本次仅做了提交前查询，记录为空，尚未提交或排队。若用户只要求查询，到此为止。"
                f"只有用户明确要求办理且有权限时，才用 {other} 按原编号首次提交一次，之后重新查询。"
            )
            return _result(original, identity, key, "absent", note)
        return _result(original, identity, key, state)
    generation, previous, _ = token
    if state == "absent":
        # absent 是查询端承诺原请求不会再生效；普通未查到、超时或最终一致性延迟应返回 pending。
        state = "retry" if previous in ("uncertain", "retry") else "failed"
    try:
        changed = _update(identity, generation, previous, state)
    except OSError, sqlite3.Error:
        changed = None
    if not changed:
        return _result(original, identity, key, "invalid", "核对期间状态有变化，请重新查账。")
    state = changed[0]
    note = ""
    if state == "retry":
        note = "已确认原提交未生效且不会再生效。仅在授权允许时，按完全相同的业务编号和参数重试一次。"
    elif state == "failed":
        note = "业务核验未通过，禁止重复提交。"
    return _result(original, identity, key, state, note)
