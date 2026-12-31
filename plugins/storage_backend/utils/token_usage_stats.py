"""本机 token 用量统计：增量统计表 + 首次全量回填（个人信息页热力图用）。

数据来源是 assistant 消息的 ``token_usage``（input / output，见 运行时.
``_build_token_usage``）与 ``model_name``，按消息本地时间戳切日；``estimated``
的本地估算值不计。

存储（与 sessions.db 同库，经 DatabaseManager 单例）：

- ``token_usage_daily(day, input, output, cache_read, cache_write, uncached_input, unknown_input)``：
  每日合计以及缓存读取、写入、未命中和未上报的输入
- ``token_usage_dirty(session_id, stamp)``：消息变动后待核对的会话版本
- ``token_usage_daily_models(day, model, total, input, output)``：每日每模型合计与输入/输出拆分
- ``token_usage_sessions(session_id, contrib)``：每个会话已计入的贡献快照（JSON）
- ``token_usage_meta(key, value)``：``backfilled`` 存版本号，升版后自动重算一次

增量路径：``SessionRepository.save`` 成功后调 ``record_session_usage``，重算该会话
贡献并与快照做差，只写差值；``delete`` 成功后调 ``record_session_deleted`` 回退。
首次读取或升版时全量回填，重启后首个写入恢复增量统计。SQLite 在会话事务中
登记发生变化的 ID，统计页读取时补齐退出、并发保存或异常打断的更新。
"""

from __future__ import annotations

import datetime as _dt
import json
import threading
from typing import Any, Dict, List, Optional

from loguru import logger

from ..dependencies import contracts
SessionUsageReadCapability = contracts.SessionUsageReadCapability


_DEFAULT_DAYS = 368  # 53 周 × 7 天 - 3，与热力图列对齐
_BACKFILL_VERSION = "3"  # 修正旧版重启前后漏记，单列记录未上报缓存明细的输入

_sync_lock = threading.Lock()  # 串行化回填 / 增量写入 / 待处理补差
_pending_lock = threading.Lock()
_pending_sids: set = set()
_backfilled = False
_backfilling = False
_tables_ready = False
_resume_checked = False

_TABLE_DDL = (
    "CREATE TABLE IF NOT EXISTS token_usage_daily ("
    "day TEXT PRIMARY KEY, input INTEGER NOT NULL DEFAULT 0, output INTEGER NOT NULL DEFAULT 0, "
    "cache_read INTEGER NOT NULL DEFAULT 0, cache_write INTEGER NOT NULL DEFAULT 0, "
    "uncached_input INTEGER NOT NULL DEFAULT 0, unknown_input INTEGER NOT NULL DEFAULT 0)",
    "CREATE TABLE IF NOT EXISTS token_usage_daily_models ("
    "day TEXT NOT NULL, model TEXT NOT NULL, total INTEGER NOT NULL DEFAULT 0, "
    "input INTEGER NOT NULL DEFAULT 0, output INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (day, model))",
    "CREATE TABLE IF NOT EXISTS token_usage_sessions ("
    "session_id TEXT PRIMARY KEY, contrib TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS token_usage_dirty (session_id TEXT PRIMARY KEY, stamp BLOB NOT NULL)",
    "CREATE TABLE IF NOT EXISTS token_usage_meta (key TEXT PRIMARY KEY, value TEXT)",
)
# 旧库已有表：CREATE TABLE IF NOT EXISTS 不会补列，逐列 ALTER 迁移
_TABLE_COLUMN_MIGRATIONS = {
    "token_usage_daily": (
        ("cache_read", "cache_read INTEGER NOT NULL DEFAULT 0"),
        ("cache_write", "cache_write INTEGER NOT NULL DEFAULT 0"),
        ("uncached_input", "uncached_input INTEGER NOT NULL DEFAULT 0"),
        ("unknown_input", "unknown_input INTEGER NOT NULL DEFAULT 0"),
    ),
    "token_usage_daily_models": (
        ("input", "input INTEGER NOT NULL DEFAULT 0"),
        ("output", "output INTEGER NOT NULL DEFAULT 0"),
    ),
}


def _get_db():
    """与会话存储共用的 DatabaseManager 单例；未连接返回 None。"""
    try:
        from .db_manager import DatabaseManager

        db = DatabaseManager()
        if db is None or getattr(db, "_conn", None) is None:
            return None
        return db
    except Exception:
        return None


def _get_engine():
    try:
        from ..dependencies import active

        return active()
    except Exception:
        return None


def _message_day(msg: Dict[str, Any]) -> Optional[_dt.date]:
    """消息所属本地日期：优先 timestamp 字符串（YYYY-MM-DD…），回退 ts_ms。"""
    ts = msg.get("timestamp")
    if isinstance(ts, str) and len(ts) >= 10 and ts[4] == "-" and ts[7] == "-":
        try:
            return _dt.date.fromisoformat(ts[:10])
        except ValueError:
            pass
    ts_ms = msg.get("ts_ms")
    if isinstance(ts_ms, (int, float)) and 0 < ts_ms < 4_102_444_800_000:  # 2100 年前
        try:
            return _dt.datetime.fromtimestamp(ts_ms / 1000.0).date()
        except (OverflowError, OSError, ValueError):
            return None
    return None


def _usage_cache_parts(usage: Dict[str, Any], inp: int) -> tuple:
    """单条 token_usage → (cache_read, cache_write, uncached_plain) 归一三块。

    命中率分母 = cache_read + cache_write + uncached_plain（与 CacheStats.hit_rate
    同口径：OpenAI 语义下 prompt 已含 read；Anthropic 语义下 input 与缓存并列）。
    缺缓存字段的旧消息整段 input 计未命中。
    """
    try:
        read = int(usage.get("cache_read") or 0)
        write = int(usage.get("cache_write_5m") or 0) + int(usage.get("cache_write_1h") or 0)
    except (TypeError, ValueError):
        return 0, 0, inp
    includes = usage.get("input_includes_cache")
    if includes is True:
        # Anthropic 通道归一后的 prompt 已包含写入量。旧记录保持原有计算方式。
        plain = max(0, inp - read - (write if usage.get("input_includes_cache_write") else 0))
    elif includes is False:
        plain = inp
    else:
        return 0, 0, inp
    return read, write, plain


def _cache_totals(usage: dict, inp: int) -> tuple[int, int, int, int]:
    # 旧记录没有上报标记，沿用原有解释，不从零值猜测供应商是否支持缓存。
    if usage.get("cache_reported") is False:
        return 0, 0, 0, inp
    return (*_usage_cache_parts(usage, inp), 0)


def _contribution(messages) -> Dict[str, Any]:
    """单个会话的消息列表 → 贡献快照。

    ``{"days": {day: [in, out]}, "cache": {day: [read, write, plain, unknown]},
    "models": {day: {model: [in, out]}}}``。
    """
    days: Dict[str, list] = {}
    cache: Dict[str, list] = {}
    models: Dict[str, Dict[str, list]] = {}
    for msg in messages or []:
        if not isinstance(msg, dict) or msg.get("role") != "assistant":
            continue
        usage = msg.get("token_usage")
        if not isinstance(usage, dict) or usage.get("estimated"):
            continue
        try:
            inp = int(usage.get("input") or 0)
            out = int(usage.get("output") or 0)
        except (TypeError, ValueError):
            continue
        if inp <= 0 and out <= 0:
            continue
        # 只有 _message_day 校验过的规范日期才在 days 里。缺失或异常时间仍逐条走 ts_ms 回退。
        stamp = msg.get("timestamp")
        day_iso = stamp[:10] if isinstance(stamp, str) else ""
        slot = days.get(day_iso)
        if slot is None:
            day = _message_day(msg)
            if day is None:
                continue
            day_iso = day.isoformat()
            slot = days.setdefault(day_iso, [0, 0])
            cache.setdefault(day_iso, [0, 0, 0, 0])
            models.setdefault(day_iso, {})
        cslot = cache[day_iso]
        by_model = models[day_iso]
        slot[0] += inp
        slot[1] += out
        read, written, plain, unknown = _cache_totals(usage, inp)
        cslot[0] += read
        cslot[1] += written
        cslot[2] += plain
        cslot[3] += unknown
        model = str(msg.get("model_name") or "").strip() or "未知模型"
        mslot = by_model.get(model)
        if mslot is None:
            mslot = by_model[model] = [0, 0]
        mslot[0] += inp
        mslot[1] += out
    return {"days": days, "cache": cache, "models": models}


def _dump_contrib(contrib: Dict[str, Any]) -> str:
    return json.dumps(contrib, ensure_ascii=False, separators=(",", ":"))


def _ensure_tables(db) -> bool:
    global _tables_ready
    if _tables_ready:
        return True
    for sql in _TABLE_DDL:
        ok, err = db.execute_sql(sql)
        if not ok:
            logger.debug(f"[TokenUsage] 建表失败: {err}")
            return False
    for table, cols in _TABLE_COLUMN_MIGRATIONS.items():
        ok, rows = db.execute_sql(f"PRAGMA table_info({table})")
        if not ok:
            logger.debug(f"[TokenUsage] 读取表结构失败 {table}: {rows}")
            return False
        have = {str(r.get("name")) for r in rows if isinstance(r, dict)}
        for name, ddl in cols:
            if name in have:
                continue
            ok, err = db.execute_sql(f"ALTER TABLE {table} ADD COLUMN {ddl}")
            if not ok:
                logger.debug(f"[TokenUsage] 迁移列失败 {table}.{name}: {err}")
                return False
    # 更新消息与登记 ID 同事务。用版本戳保护读取期间再次保存的会话。
    ok, columns = db.execute_sql("PRAGMA table_info(sessions)")
    if not ok:
        return False
    if {"session_id", "messages"} <= {r["name"] for r in columns}:
        for name, event, ref in (
            ("insert", "INSERT", "NEW"),
            ("update", "UPDATE OF messages", "NEW"),
            ("delete", "DELETE", "OLD"),
        ):
            changed = "WHEN OLD.messages IS NOT NEW.messages" if name == "update" else ""
            ok, error = db.execute_sql(
                f"CREATE TRIGGER IF NOT EXISTS token_usage_{name} AFTER {event} ON sessions {changed} BEGIN "
                f"INSERT INTO token_usage_dirty VALUES({ref}.session_id, randomblob(16)) "
                "ON CONFLICT(session_id) DO UPDATE SET stamp=excluded.stamp; END"
            )
            if not ok:
                logger.warning(f"[TokenUsage] 登记会话变更失败: {error}")
                return False
    _tables_ready = True
    return True


def _load_contrib(conn, sid: str) -> Optional[Dict[str, Any]]:
    row = conn.execute("SELECT contrib FROM token_usage_sessions WHERE session_id = ?", (sid,)).fetchone()
    if row is None:
        return None
    data = json.loads(row[0])
    if not isinstance(data, dict):
        raise ValueError("无效的会话用量快照")
    return data


def _model_pair(value) -> tuple:
    """模型快照值归一为 (input, output)：新格式 [in, out]，旧格式 int 视为合计。"""
    if isinstance(value, (list, tuple)) and len(value) >= 2:
        try:
            return int(value[0] or 0), int(value[1] or 0)
        except (TypeError, ValueError):
            return 0, 0
    try:
        return 0, int(value or 0)
    except (TypeError, ValueError):
        return 0, 0


def _delta_statements(old: Dict[str, Any], new: Dict[str, Any]) -> List[tuple]:
    """old → new 的差值写语句（只含非零差值）。"""
    stmts: List[tuple] = []
    old_days = old.get("days") or {}
    new_days = new.get("days") or {}
    old_cache = old.get("cache") or {}
    new_cache = new.get("cache") or {}
    for day in set(old_days) | set(new_days) | set(old_cache) | set(new_cache):
        o = old_days.get(day) or [0, 0]
        n = new_days.get(day) or [0, 0]
        di = int(n[0] or 0) - int(o[0] or 0)
        do = int(n[1] or 0) - int(o[1] or 0)
        oc = old_cache.get(day) or [0, 0, 0]
        nc = new_cache.get(day) or [0, 0, 0]
        dr = int(nc[0] or 0) - int(oc[0] or 0)
        dw = int(nc[1] or 0) - int(oc[1] or 0)
        dp = int(nc[2] or 0) - int(oc[2] or 0)
        du = (nc[3] if len(nc) > 3 else 0) - (oc[3] if len(oc) > 3 else 0)
        if di or do or dr or dw or dp or du:
            stmts.append(
                (
                    "INSERT INTO token_usage_daily(day, input, output, cache_read, cache_write, uncached_input, "
                    "unknown_input) VALUES(?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(day) DO UPDATE SET input = input + excluded.input, "
                    "output = output + excluded.output, cache_read = cache_read + excluded.cache_read, "
                    "cache_write = cache_write + excluded.cache_write, "
                    "uncached_input = uncached_input + excluded.uncached_input, "
                    "unknown_input = unknown_input + excluded.unknown_input",
                    (day, di, do, dr, dw, dp, du),
                )
            )
    old_models = old.get("models") or {}
    new_models = new.get("models") or {}
    for day in set(old_models) | set(new_models):
        od = old_models.get(day) or {}
        nd = new_models.get(day) or {}
        for model in set(od) | set(nd):
            oi, oo = _model_pair(od.get(model))
            ni, no = _model_pair(nd.get(model))
            di = ni - oi
            do = no - oo
            if di or do:
                stmts.append(
                    (
                        "INSERT INTO token_usage_daily_models(day, model, total, input, output) "
                        "VALUES(?, ?, ?, ?, ?) "
                        "ON CONFLICT(day, model) DO UPDATE SET total = total + excluded.total, "
                        "input = input + excluded.input, output = output + excluded.output",
                        (day, model, di + do, di, do),
                    )
                )
    return stmts


def _apply_statements(conn, statements: list[tuple]) -> None:
    for sql, params in statements:
        conn.execute(sql, params)


def _session_delta(sid: str, old: dict, new: dict) -> list[tuple]:
    if not new.get("days"):
        new = {}
    if old == new:
        return []
    stmts = _delta_statements(old, new)
    if new:
        stmts.append(
            (
                "INSERT INTO token_usage_sessions(session_id, contrib) VALUES(?, ?) "
                "ON CONFLICT(session_id) DO UPDATE SET contrib = excluded.contrib",
                (sid, _dump_contrib(new)),
            )
        )
    else:
        stmts.append(("DELETE FROM token_usage_sessions WHERE session_id = ?", (sid,)))
    return stmts


def _ready_engine():
    engine = _get_engine()
    if (
        engine is None
        or getattr(engine, "id", None) == "__builtin_noop__"
        or not getattr(engine, "is_initialized", True)
    ):
        raise RuntimeError("会话存储未就绪")
    return engine


def _read_contribution(db, engine, sid: str) -> dict:
    if getattr(engine, "id", None) == "sqlite":
        # get_full_messages 把读取失败和空会话都返回为 []。只有确认已删除时才能撤销旧统计。
        if isinstance(engine, SessionUsageReadCapability):
            messages = engine.get_usage_messages(sid)
        else:
            session = engine.get_full_session(sid)
            messages = session.get("messages") if session is not None else None
        if messages is None:
            ok, rows = db.execute_sql("SELECT 1 FROM sessions WHERE session_id=?", (sid,))
            if ok and not rows:
                return {}
            raise RuntimeError("会话暂时无法读取")
    else:
        messages = engine.get_full_messages(sid)
    if not isinstance(messages, list):
        raise RuntimeError("会话用量读取失败")
    return _contribution(messages)


def _drain_pending_locked(db) -> None:
    ok, rows = db.execute_sql("SELECT session_id, stamp FROM token_usage_dirty")
    if not ok:
        raise RuntimeError(rows)
    dirty = {row["session_id"]: row["stamp"] for row in rows}
    with _pending_lock:
        batch = _pending_sids.union(dirty)
        _pending_sids.clear()
    if not batch:
        return
    try:
        engine = _ready_engine()
        # 读取和解压在写锁外进行。跨进程必须先认领同一版本，再按事务内的快照算差。
        changes = {sid: _read_contribution(db, engine, sid) for sid in batch}
        with db.atomic_write() as conn:
            for sid, new in changes.items():
                if sid in dirty:
                    claimed = conn.execute(
                        "DELETE FROM token_usage_dirty WHERE session_id=? AND stamp=?", (sid, dirty[sid])
                    )
                    if not claimed.rowcount:
                        continue  # 已被其他进程处理，或已有更晚的保存，下次读取时再补。
                old = _load_contrib(conn, sid) or {}
                _apply_statements(conn, _session_delta(sid, old, new))
    except Exception:
        with _pending_lock:
            _pending_sids.update(batch)
        raise


def _iter_all_sessions(db, engine):
    """先固定 ID，防止按更新时间分页时保存操作让会话跨页重复。"""
    if getattr(engine, "id", None) == "sqlite":
        ok, rows = db.execute_sql("SELECT session_id FROM sessions")
        if not ok:
            raise RuntimeError("会话列表暂不可用")
        for row in rows:
            yield row["session_id"]
        return
    offset = 0
    page = 200
    seen = set()
    while True:
        rows = engine.get_sessions_lightweight(limit=page, offset=offset)
        if not isinstance(rows, (list, tuple)):
            raise RuntimeError("会话列表暂不可用")
        for row in rows:
            sid = row.get("session_id")
            if not sid or sid in seen:
                raise RuntimeError("回填时会话列表已变动，请重试")
            seen.add(sid)
            yield sid
        if len(rows) < page:
            return
        offset += page


def _backfill_locked(db) -> None:
    """读取完成后一次性提交统计与版本号。失败保留旧统计，下次读取重试。"""
    engine = _ready_engine()
    stmts = [
        ("DELETE FROM token_usage_daily", ()),
        ("DELETE FROM token_usage_daily_models", ()),
        ("DELETE FROM token_usage_sessions", ()),
    ]
    for sid in list(_iter_all_sessions(db, engine)):
        stmts.extend(_session_delta(sid, {}, _read_contribution(db, engine, sid)))
    stmts.append(
        (
            "INSERT INTO token_usage_meta(key, value) VALUES('backfilled', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (_BACKFILL_VERSION,),
        )
    )
    with db.atomic_write() as conn:
        # 另一进程可能在本次全量读取期间已完成升级并接收了新用量。
        if not _current_version(db):
            _apply_statements(conn, stmts)


def _current_version(db) -> bool:
    ok, rows = db.execute_sql("SELECT value FROM token_usage_meta WHERE key = 'backfilled'")
    return bool(ok and rows and rows[0].get("value") == _BACKFILL_VERSION)


def ensure_backfilled() -> bool:
    """首次读取全量回填，后续只核对待补差会话。"""
    global _backfilled, _backfilling
    db = _get_db()
    if db is None:
        return False
    with _sync_lock:
        try:
            if not _ensure_tables(db):
                return False
            if not _backfilled and not _current_version(db):
                _backfilling = True
                _backfill_locked(db)
            _backfilled = True
            _drain_pending_locked(db)
            return True
        except Exception as exc:
            logger.warning(f"[TokenUsage] 回填失败: {exc}")
            return False
        finally:
            _backfilling = False


def _record_change(session_id: str, messages) -> None:
    """重启后首次保存只读版本号，禁止在会话保存线程触发全量扫描或建表。"""
    global _backfilled, _resume_checked
    sid = str(session_id or "")
    if not sid:
        return
    if _backfilling or not _sync_lock.acquire(blocking=False):
        with _pending_lock:
            _pending_sids.add(sid)
        return
    try:
        if not _backfilled and _resume_checked:
            return
        db = _get_db()
        if db is None:
            return
        if not _backfilled:
            _backfilled = _current_version(db)
            _resume_checked = True
            if not _backfilled:
                return
        new = _contribution(messages) if messages else {}
        with db.atomic_write() as conn:
            old = _load_contrib(conn, sid) or {}
            statements = _session_delta(sid, old, new)
            if not statements:
                return
            # 另一进程可能已补算并清除登记，迟到的保存回调不能覆盖它的结果。
            if not conn.execute("SELECT 1 FROM token_usage_dirty WHERE session_id=?", (sid,)).fetchone():
                if conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='token_usage_update'"
                ).fetchone():
                    return
            _apply_statements(conn, statements)
    except Exception as exc:
        with _pending_lock:
            _pending_sids.add(sid)
        logger.debug(f"[TokenUsage] 增量更新失败 {sid[:8]}: {exc}")
    finally:
        _sync_lock.release()


def record_session_usage(session_id: str, messages) -> None:
    _record_change(session_id, messages)


def record_session_deleted(session_id: str) -> None:
    _record_change(session_id, None)


def load_daily_usage(today: Optional[_dt.date] = None, days: int = _DEFAULT_DAYS) -> Dict[str, Any]:
    """个人信息页入口：确保已回填后从统计表读近 ``days`` 天的每日用量与按模型合计。"""
    today = today or _dt.date.today()
    start = today - _dt.timedelta(days=days - 1)
    result: Dict[str, Any] = {
        "start": start.isoformat(),
        "end": today.isoformat(),
        "days": {},
        "models": [],
        "cache": {"read": 0, "write": 0, "uncached": 0},
    }
    db = _get_db()
    if db is None:
        return collect_daily_usage(today=today, days=days)
    if not ensure_backfilled():
        # 读失败时不要把已提交的快照替换成不完整的扫描结果。
        if not _tables_ready:
            return collect_daily_usage(today=today, days=days)
        ok, previous = db.execute_sql("SELECT value FROM token_usage_meta WHERE key = 'backfilled'")
        if not ok or not previous:
            return collect_daily_usage(today=today, days=days)
        result["stale"] = True
    ok, rows = db.execute_sql(
        "SELECT day, input, output, cache_read, cache_write, uncached_input, unknown_input FROM token_usage_daily "
        "WHERE day >= ? AND day <= ?",
        (result["start"], result["end"]),
    )
    if ok and rows:
        for row in rows:
            inp = int(row.get("input") or 0)
            out = int(row.get("output") or 0)
            if inp > 0 or out > 0:
                result["days"][str(row.get("day"))] = [inp, out]
            result["cache"]["read"] += int(row.get("cache_read") or 0)
            result["cache"]["write"] += int(row.get("cache_write") or 0)
            result["cache"]["uncached"] += int(row.get("uncached_input") or 0)
            if unknown := row.get("unknown_input"):
                result["cache"]["unknown"] = result["cache"].get("unknown", 0) + int(unknown)
    ok, rows = db.execute_sql(
        "SELECT model, SUM(total) AS total, SUM(input) AS input, SUM(output) AS output "
        "FROM token_usage_daily_models "
        "WHERE day >= ? AND day <= ? GROUP BY model HAVING SUM(total) > 0 "
        "ORDER BY total DESC, model ASC LIMIT 5",
        (result["start"], result["end"]),
    )
    if ok and rows:
        result["models"] = [
            [
                str(r.get("model") or "未知模型"),
                int(r.get("total") or 0),
                int(r.get("input") or 0),
                int(r.get("output") or 0),
            ]
            for r in rows
        ]
    return result


# ---------------------------------------------------------------------------
# 全量扫描（JSON 回退 / 无 SQLite 时使用；也是回填逻辑的参照实现）
# ---------------------------------------------------------------------------


def _iter_sessions(engine, start_iso: str):
    """按 updated_at 倒序分页遍历窗口可达的会话；比窗口更早就停。"""
    page = 200
    offset = 0
    while True:
        try:
            rows = engine.get_sessions_lightweight(limit=page, offset=offset)
        except Exception:
            return
        if not rows:
            return
        stop = False
        for row in rows:
            if not isinstance(row, dict):
                continue
            updated = str(row.get("updated_at") or "")
            if updated and updated[:10] < start_iso:
                stop = True
                break
            yield row
        if stop or len(rows) < page:
            return
        offset += page


def collect_daily_usage(today: Optional[_dt.date] = None, days: int = _DEFAULT_DAYS) -> Dict[str, Any]:
    """全量扫描近 ``days`` 天各日 token 用量与按模型合计（无统计表时的回退路径）。"""
    today = today or _dt.date.today()
    start = today - _dt.timedelta(days=days - 1)
    result: Dict[str, Any] = {
        "start": start.isoformat(),
        "end": today.isoformat(),
        "days": {},
        "models": [],
        "cache": {"read": 0, "write": 0, "uncached": 0},
    }
    engine = _get_engine()
    if engine is None or not hasattr(engine, "get_sessions_lightweight") or not hasattr(engine, "get_full_messages"):
        return result

    daily: Dict[str, list] = {}
    models: Dict[str, list] = {}
    cache = [0, 0, 0, 0]
    start_iso = start.isoformat()
    end_iso = today.isoformat()
    read_usage = (
        engine.get_usage_messages if isinstance(engine, SessionUsageReadCapability) else engine.get_full_messages
    )
    for light in _iter_sessions(engine, start_iso):
        sid = str(light.get("session_id") or "")
        if not sid or not light.get("message_count"):
            continue
        try:
            messages = read_usage(sid)
        except Exception:
            continue
        if not isinstance(messages, list):
            continue
        for msg in messages:
            if not isinstance(msg, dict) or msg.get("role") != "assistant":
                continue
            usage = msg.get("token_usage")
            if not isinstance(usage, dict) or usage.get("estimated"):
                continue
            try:
                inp = int(usage.get("input") or 0)
                out = int(usage.get("output") or 0)
            except (TypeError, ValueError):
                continue
            if inp <= 0 and out <= 0:
                continue
            day = _message_day(msg)
            if day is None:
                continue
            day_iso = day.isoformat()
            if day_iso < start_iso or day_iso > end_iso:
                continue
            slot = daily.setdefault(day_iso, [0, 0])
            slot[0] += inp
            slot[1] += out
            for i, count in enumerate(_cache_totals(usage, inp)):
                cache[i] += count
            model = str(msg.get("model_name") or "").strip() or "未知模型"
            mslot = models.setdefault(model, [0, 0])
            mslot[0] += inp
            mslot[1] += out

    result["days"] = daily
    result["models"] = [
        [name, pair[0] + pair[1], pair[0], pair[1]]
        for name, pair in sorted(models.items(), key=lambda kv: (-(kv[1][0] + kv[1][1]), kv[0]))[:5]
    ]
    result["cache"] = {"read": cache[0], "write": cache[1], "uncached": cache[2]}
    if cache[3]:
        result["cache"]["unknown"] = cache[3]
    return result


def clear_cache() -> None:
    """重置进程内状态（测试用）：回填标记、待处理集合与建表标记。"""
    global _backfilled, _backfilling, _tables_ready, _resume_checked
    with _sync_lock:
        _backfilled = False
        _backfilling = False
        _tables_ready = False
        _resume_checked = False
        with _pending_lock:
            _pending_sids.clear()
