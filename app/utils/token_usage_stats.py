"""本机 token 用量统计：从会话存储聚合近一年的每日用量（个人信息页热力图用）。

数据来源是 assistant 消息的 ``token_usage``（input / output，见 chat_worker.
``_build_token_usage``）与 ``model_name``，按消息本地时间戳切日。只有真实 API
返回的用法（非 ``estimated`` 本地估算）才算，避免估算值污染热力格。
"""

from __future__ import annotations

import datetime as _dt
import threading
import time
from typing import Any, Dict, Optional

_CACHE_TTL_S = 300.0
_DEFAULT_DAYS = 368  # 53 周 × 7 天 - 3，与热力图列对齐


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


def _iter_sessions(engine, start_iso: str):
    """按 updated_at 倒序分页遍历窗口可达的会话；比窗口更早就停。

    ``get_sessions_lightweight`` 走 SQL ``ORDER BY updated_at DESC LIMIT/OFFSET``，
    排序由 SQL 保证，因此遇到早于窗口的行即可整体结束，避免读全库。
    """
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
    """聚合近 ``days`` 天各日 token 用量与按模型合计。

    返回::

        {
          "start": "YYYY-MM-DD", "end": "YYYY-MM-DD",
          "days": {"YYYY-MM-DD": [input, output], ...},   # 仅含真实用量日期
          "models": [[模型名, total_tokens], ...],        # 总量降序，最多 5 项
        }

    存储未就绪 / 无引擎时返回空结构（days 空、models 空），不抛错。
    """
    today = today or _dt.date.today()
    start = today - _dt.timedelta(days=days - 1)
    result: Dict[str, Any] = {
        "start": start.isoformat(),
        "end": today.isoformat(),
        "days": {},
        "models": [],
    }
    try:
        from app.core.conversation.backend import get_session_storage

        engine = get_session_storage()
    except Exception:
        return result
    if engine is None or not hasattr(engine, "get_sessions_lightweight") or not hasattr(engine, "get_full_messages"):
        return result

    daily: Dict[str, list] = {}
    models: Dict[str, int] = {}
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
            model = str(msg.get("model_name") or "").strip() or "未知模型"
            models[model] = models.get(model, 0) + inp + out

    result["days"] = daily
    result["models"] = [[name, total] for name, total in sorted(models.items(), key=lambda kv: (-kv[1], kv[0]))[:5]]
    return result


_cache_lock = threading.Lock()
_cache: Dict[str, Any] = {"at": 0.0, "data": None}


def load_daily_usage(
    today: Optional[_dt.date] = None, days: int = _DEFAULT_DAYS, ttl_s: float = _CACHE_TTL_S
) -> Dict[str, Any]:
    """带短 TTL 缓存的聚合入口（供后台线程调用，主线程不要直接调）。"""
    now = time.time()
    with _cache_lock:
        cached = _cache.get("data")
        if cached is not None and now - float(_cache.get("at") or 0) < ttl_s:
            return cached
    data = collect_daily_usage(today=today, days=days)
    with _cache_lock:
        _cache["at"] = now
        _cache["data"] = data
    return data


def clear_cache() -> None:
    """清空聚合缓存（测试 / 手动刷新用）。"""
    with _cache_lock:
        _cache["at"] = 0.0
        _cache["data"] = None
