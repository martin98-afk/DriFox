"""本机 token 用量统计：增量统计表 + 首次全量回填（个人信息页热力图用）。

数据来源是 assistant 消息的 ``token_usage``（input / output，见 chat_worker.
``_build_token_usage``）与 ``model_name``，按消息本地时间戳切日；``estimated``
的本地估算值不计。

存储（与 sessions.db 同库，经 DatabaseManager 单例）：

- ``token_usage_daily(day, input, output, cache_read, cache_write, uncached_input)``：
  每日合计 + 缓存归一三块（读取 / 写入 / 未命中）
- ``token_usage_daily_models(day, model, total, input, output)``：每日每模型合计与输入/输出拆分
- ``token_usage_sessions(session_id, contrib)``：每个会话已计入的贡献快照（JSON）
- ``token_usage_meta(key, value)``：``backfilled`` 存版本号，升版后自动重算一次

增量路径：``SessionRepository.save`` 成功后调 ``record_session_usage``，重算该会话
贡献并与快照做差，只写差值；``delete`` 成功后调 ``record_session_deleted`` 回退。
首次使用（打开个人信息页）时 ``ensure_backfilled`` 全量回填一次；回填期间发生的
保存/删除记入待处理集合，回填结束后补差。
"""

from __future__ import annotations

import datetime as _dt
import json
import threading
from typing import Any, Dict, List, Optional

from loguru import logger

_DEFAULT_DAYS = 368  # 53 周 × 7 天 - 3，与热力图列对齐
_BACKFILL_VERSION = "2"  # 2: 缓存三列 + 模型输入/输出拆分（旧值 "1" 触发重算）

_sync_lock = threading.Lock()  # 串行化回填 / 增量写入 / 待处理补差
_pending_lock = threading.Lock()
_pending_sids: set = set()
_backfilled = False
_backfilling = False
_tables_ready = False

_TABLE_DDL = (
    "CREATE TABLE IF NOT EXISTS token_usage_daily ("
    "day TEXT PRIMARY KEY, input INTEGER NOT NULL DEFAULT 0, output INTEGER NOT NULL DEFAULT 0, "
    "cache_read INTEGER NOT NULL DEFAULT 0, cache_write INTEGER NOT NULL DEFAULT 0, "
    "uncached_input INTEGER NOT NULL DEFAULT 0)",
    "CREATE TABLE IF NOT EXISTS token_usage_daily_models ("
    "day TEXT NOT NULL, model TEXT NOT NULL, total INTEGER NOT NULL DEFAULT 0, "
    "input INTEGER NOT NULL DEFAULT 0, output INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (day, model))",
    "CREATE TABLE IF NOT EXISTS token_usage_sessions ("
    "session_id TEXT PRIMARY KEY, contrib TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS token_usage_meta (key TEXT PRIMARY KEY, value TEXT)",
)
# 旧库已有表：CREATE TABLE IF NOT EXISTS 不会补列，逐列 ALTER 迁移
_TABLE_COLUMN_MIGRATIONS = {
    "token_usage_daily": (
        ("cache_read", "cache_read INTEGER NOT NULL DEFAULT 0"),
        ("cache_write", "cache_write INTEGER NOT NULL DEFAULT 0"),
        ("uncached_input", "uncached_input INTEGER NOT NULL DEFAULT 0"),
    ),
    "token_usage_daily_models": (
        ("input", "input INTEGER NOT NULL DEFAULT 0"),
        ("output", "output INTEGER NOT NULL DEFAULT 0"),
    ),
}


def _get_db():
    """与会话存储共用的 DatabaseManager 单例；未连接返回 None。"""
    try:
        from app.utils.db_manager import DatabaseManager

        db = DatabaseManager()
        if db is None or getattr(db, "_conn", None) is None:
            return None
        return db
    except Exception:
        return None


def _get_engine():
    try:
        from app.core.conversation.backend import get_session_storage

        return get_session_storage()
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
        plain = max(0, inp - read)
    elif includes is False:
        plain = inp
    else:
        return 0, 0, inp
    return read, write, plain


def _contribution(messages) -> Dict[str, Any]:
    """单个会话的消息列表 → 贡献快照。

    ``{"days": {day: [in, out]}, "cache": {day: [read, write, plain]},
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
        day = _message_day(msg)
        if day is None:
            continue
        day_iso = day.isoformat()
        slot = days.setdefault(day_iso, [0, 0])
        slot[0] += inp
        slot[1] += out
        read, write, plain = _usage_cache_parts(usage, inp)
        cslot = cache.setdefault(day_iso, [0, 0, 0])
        cslot[0] += read
        cslot[1] += write
        cslot[2] += plain
        model = str(msg.get("model_name") or "").strip() or "未知模型"
        by_model = models.setdefault(day_iso, {})
        mslot = by_model.setdefault(model, [0, 0])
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
    _tables_ready = True
    return True


def _load_contrib(db, sid: str) -> Optional[Dict[str, Any]]:
    ok, rows = db.execute_sql("SELECT contrib FROM token_usage_sessions WHERE session_id = ?", (sid,))
    if not ok or not rows:
        return None
    try:
        data = json.loads(rows[0].get("contrib") or "{}")
    except Exception:
        return None
    return data if isinstance(data, dict) else None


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
        if di or do or dr or dw or dp:
            stmts.append(
                (
                    "INSERT INTO token_usage_daily(day, input, output, cache_read, cache_write, uncached_input) "
                    "VALUES(?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(day) DO UPDATE SET input = input + excluded.input, "
                    "output = output + excluded.output, cache_read = cache_read + excluded.cache_read, "
                    "cache_write = cache_write + excluded.cache_write, "
                    "uncached_input = uncached_input + excluded.uncached_input",
                    (day, di, do, dr, dw, dp),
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


def _apply_session_locked(db, sid: str, new: Dict[str, Any]) -> None:
    old = _load_contrib(db, sid) or {}
    if old == new:
        return
    stmts = _delta_statements(old, new)
    stmts.append(
        (
            "INSERT INTO token_usage_sessions(session_id, contrib) VALUES(?, ?) "
            "ON CONFLICT(session_id) DO UPDATE SET contrib = excluded.contrib",
            (sid, _dump_contrib(new)),
        )
    )
    db.execute_sql_batch_immediate(stmts)


def _delete_session_locked(db, sid: str) -> None:
    old = _load_contrib(db, sid)
    if old is None:
        return
    stmts = _delta_statements(old, {})
    stmts.append(("DELETE FROM token_usage_sessions WHERE session_id = ?", (sid,)))
    db.execute_sql_batch_immediate(stmts)


def _reconcile_locked(db, sid: str) -> None:
    """按库内最新消息重算该会话贡献（回填期间积压的保存/删除补差）。"""
    engine = _get_engine()
    if engine is None:
        return
    try:
        messages = engine.get_full_messages(sid)
    except Exception:
        return
    if not isinstance(messages, list):
        return
    if not messages:
        _delete_session_locked(db, sid)
    else:
        _apply_session_locked(db, sid, _contribution(messages))


def _drain_pending_locked() -> None:
    db = _get_db()
    if db is None:
        return
    while True:
        with _pending_lock:
            if not _pending_sids:
                return
            batch = list(_pending_sids)
            _pending_sids.clear()
        for sid in batch:
            try:
                _reconcile_locked(db, sid)
            except Exception as exc:  # noqa: BLE001 - 单会话补差失败不拖垮其余
                logger.debug(f"[TokenUsage] 补差失败 {sid[:8]}: {exc}")


def _iter_all_sessions(engine):
    """分页遍历全部会话轻量行（回填用）。"""
    page = 200
    offset = 0
    while True:
        try:
            rows = engine.get_sessions_lightweight(limit=page, offset=offset)
        except Exception:
            return
        if not rows:
            return
        for row in rows:
            if isinstance(row, dict):
                yield row
        if len(rows) < page:
            return
        offset += page


def _backfill_locked(db) -> None:
    """首次 / 升版全量回填：清空统计表，按库内全部会话重建。"""
    global _backfilling
    _backfilling = True
    try:
        db.execute_sql_batch_immediate(
            [
                ("DELETE FROM token_usage_daily", ()),
                ("DELETE FROM token_usage_daily_models", ()),
                ("DELETE FROM token_usage_sessions", ()),
            ]
        )
        daily: Dict[str, list] = {}
        cache: Dict[str, list] = {}
        models: Dict[str, Dict[str, list]] = {}
        session_rows: List[tuple] = []
        engine = _get_engine()
        if engine is not None:
            for light in _iter_all_sessions(engine):
                sid = str(light.get("session_id") or "")
                if not sid:
                    continue
                try:
                    messages = engine.get_full_messages(sid)
                except Exception:
                    continue
                if not isinstance(messages, list):
                    continue
                contrib = _contribution(messages)
                if not contrib["days"]:
                    continue
                session_rows.append((sid, _dump_contrib(contrib)))
                for day, pair in contrib["days"].items():
                    slot = daily.setdefault(day, [0, 0])
                    slot[0] += pair[0]
                    slot[1] += pair[1]
                for day, triple in contrib["cache"].items():
                    cslot = cache.setdefault(day, [0, 0, 0])
                    cslot[0] += triple[0]
                    cslot[1] += triple[1]
                    cslot[2] += triple[2]
                for day, by_model in contrib["models"].items():
                    target = models.setdefault(day, {})
                    for model, pair in by_model.items():
                        mslot = target.setdefault(model, [0, 0])
                        mslot[0] += pair[0]
                        mslot[1] += pair[1]
        stmts: List[tuple] = []
        for day in set(daily) | set(cache):
            pair = daily.get(day) or [0, 0]
            triple = cache.get(day) or [0, 0, 0]
            stmts.append(
                (
                    "INSERT INTO token_usage_daily(day, input, output, cache_read, cache_write, uncached_input) "
                    "VALUES(?, ?, ?, ?, ?, ?)",
                    (day, pair[0], pair[1], triple[0], triple[1], triple[2]),
                )
            )
        for day, by_model in models.items():
            for model, pair in by_model.items():
                stmts.append(
                    (
                        "INSERT INTO token_usage_daily_models(day, model, total, input, output) "
                        "VALUES(?, ?, ?, ?, ?)",
                        (day, model, pair[0] + pair[1], pair[0], pair[1]),
                    )
                )
        for sid, blob in session_rows:
            stmts.append(("INSERT INTO token_usage_sessions(session_id, contrib) VALUES(?, ?)", (sid, blob)))
        stmts.append(
            (
                "INSERT INTO token_usage_meta(key, value) VALUES('backfilled', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (_BACKFILL_VERSION,),
            )
        )
        db.execute_sql_batch_immediate(stmts)
    finally:
        _backfilling = False


def ensure_backfilled() -> bool:
    """确保统计表已建立并完成首次回填；返回是否可用。"""
    global _backfilled
    if _backfilled:
        return True
    db = _get_db()
    if db is None:
        return False
    with _sync_lock:
        if _backfilled:
            return True
        if not _ensure_tables(db):
            return False
        ok, rows = db.execute_sql("SELECT value FROM token_usage_meta WHERE key = 'backfilled'")
        if ok and rows and str(rows[0].get("value") or "") == _BACKFILL_VERSION:
            _backfilled = True
            return True
        try:
            _backfill_locked(db)
        except Exception as exc:  # noqa: BLE001 - 回填失败下次再试
            logger.warning(f"[TokenUsage] 回填失败: {exc}")
            return False
        _backfilled = True
        _drain_pending_locked()
        return True


def record_session_usage(session_id: str, messages) -> None:
    """会话保存成功后的增量入口（SessionRepository.save 调用）。"""
    sid = str(session_id or "")
    if not sid:
        return
    if not _backfilled:
        if _backfilling:
            with _pending_lock:
                _pending_sids.add(sid)
        return
    if not _sync_lock.acquire(blocking=False):
        with _pending_lock:
            _pending_sids.add(sid)
        return
    try:
        db = _get_db()
        if db is not None:
            _apply_session_locked(db, sid, _contribution(messages))
        _drain_pending_locked()
    except Exception as exc:  # noqa: BLE001 - 统计失败不影响会话保存
        logger.debug(f"[TokenUsage] 增量更新失败 {sid[:8]}: {exc}")
    finally:
        _sync_lock.release()


def record_session_deleted(session_id: str) -> None:
    """会话删除成功后的回退入口（SessionRepository.delete 调用）。"""
    sid = str(session_id or "")
    if not sid or not _backfilled:
        return
    if not _sync_lock.acquire(blocking=False):
        with _pending_lock:
            _pending_sids.add(sid)
        return
    try:
        db = _get_db()
        if db is not None:
            _delete_session_locked(db, sid)
        _drain_pending_locked()
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"[TokenUsage] 删除回退失败 {sid[:8]}: {exc}")
    finally:
        _sync_lock.release()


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
    if db is None or not ensure_backfilled():
        # 无 SQLite 存储（JSON 回退）时退回全量扫描
        return collect_daily_usage(today=today, days=days)
    ok, rows = db.execute_sql(
        "SELECT day, input, output, cache_read, cache_write, uncached_input FROM token_usage_daily "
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
    ok, rows = db.execute_sql(
        "SELECT model, SUM(total) AS total, SUM(input) AS input, SUM(output) AS output "
        "FROM token_usage_daily_models "
        "WHERE day >= ? AND day <= ? GROUP BY model HAVING total > 0 "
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
    cache = [0, 0, 0]
    start_iso = start.isoformat()
    end_iso = today.isoformat()
    for light in _iter_sessions(engine, start_iso):
        sid = str(light.get("session_id") or "")
        if not sid or not light.get("message_count"):
            continue
        try:
            messages = engine.get_full_messages(sid)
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
            read, write, plain = _usage_cache_parts(usage, inp)
            cache[0] += read
            cache[1] += write
            cache[2] += plain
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
    return result


def clear_cache() -> None:
    """重置进程内状态（测试用）：回填标记、待处理集合与建表标记。"""
    global _backfilled, _backfilling, _tables_ready
    with _sync_lock:
        _backfilled = False
        _backfilling = False
        _tables_ready = False
        with _pending_lock:
            _pending_sids.clear()
