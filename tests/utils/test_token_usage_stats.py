"""Token 用量统计回归：全量扫描回退 + 增量统计表（回填 / 增量 / 回退）。"""

import sqlite3
from datetime import date, datetime

import pytest

from app.utils import token_usage_stats


@pytest.fixture(autouse=True)
def _reset_stats_state():
    token_usage_stats.clear_cache()
    yield
    token_usage_stats.clear_cache()


class _FakeEngine:
    def __init__(self, sessions):
        self._sessions = sessions  # [(light, messages)]，须按 updated_at 降序

    def get_sessions_lightweight(self, limit=100, offset=0, project=None):
        rows = [light for light, _ in self._sessions]
        return rows[offset : offset + limit]

    def get_full_messages(self, sid):
        for light, messages in self._sessions:
            if light["session_id"] == sid:
                return messages
        return []


class _FakeDB:
    """DatabaseManager 的最小替身：内存 sqlite + 两个接口。"""

    def __init__(self):
        self._conn = sqlite3.connect(":memory:")
        self._conn.row_factory = sqlite3.Row

    def execute_sql(self, sql, params=()):
        try:
            cur = self._conn.execute(sql, params)
            if sql.strip().upper().startswith(("SELECT", "PRAGMA")):
                return True, [dict(r) for r in cur.fetchall()]
            self._conn.commit()
            return True, cur.rowcount
        except Exception as exc:  # noqa: BLE001
            return False, str(exc)

    def execute_sql_batch_immediate(self, statements):
        try:
            for sql, params in statements:
                self._conn.execute(sql, params)
            self._conn.commit()
            return True, []
        except Exception as exc:  # noqa: BLE001
            self._conn.rollback()
            return False, str(exc)


def _sample_sessions():
    ts_ms = int(datetime(2026, 12, 19, 12, 0, 0).timestamp() * 1000)
    s1_msgs = [
        {"role": "user", "timestamp": "2026-12-20 09:00:00", "content": "hi"},
        {
            "role": "assistant",
            "timestamp": "2026-12-20 10:00:00",
            "model_name": "claude-sonnet-4-5",
            "token_usage": {"input": 1200, "output": 300, "total": 1500},
        },
        {
            "role": "assistant",
            "timestamp": "2026-12-20 11:00:00",
            "model_name": "claude-sonnet-4-5",
            # 本地估算（estimated）不是真实 API 用量，不计
            "token_usage": {"input": 100, "output": 50, "estimated": True},
        },
        {
            "role": "assistant",
            "timestamp": "2026-12-23 09:00:00",
            "model_name": "deepseek-v3",
            "token_usage": {"input": 800, "output": 200, "total": 1000},
        },
        {
            "role": "assistant",
            "ts_ms": ts_ms,
            "model_name": "gpt-5",
            "token_usage": {"input": 50, "output": 10},
        },
        # 压缩记录等非日期时间戳应跳过
        {"role": "assistant", "timestamp": "压缩记录", "token_usage": {"input": 999, "output": 1}},
    ]
    return [
        ({"session_id": "s1", "updated_at": "2026-12-20 10:00:00", "message_count": 6}, s1_msgs),
        (
            # 窗口内但消息早于起点 → 不计入窗口
            {"session_id": "old-msg", "updated_at": "2026-06-01 10:00:00", "message_count": 1},
            [
                {
                    "role": "assistant",
                    "timestamp": "2025-12-20 10:00:00",
                    "token_usage": {"input": 7, "output": 7},
                }
            ],
        ),
        (
            # updated_at 早于窗口起点 → 扫描路径整会话跳过（倒序遇早即停）
            {"session_id": "old", "updated_at": "2025-01-01 08:00:00", "message_count": 1},
            [
                {
                    "role": "assistant",
                    "timestamp": "2024-06-01 10:00:00",
                    "token_usage": {"input": 9, "output": 9},
                }
            ],
        ),
    ]


def _setup(monkeypatch, sessions):
    db = _FakeDB()
    engine = _FakeEngine(sessions)
    monkeypatch.setattr(token_usage_stats, "_get_db", lambda: db)
    monkeypatch.setattr(token_usage_stats, "_get_engine", lambda: engine)
    return db, engine


# ---------------------------------------------------------------------------
# 全量扫描回退路径 collect_daily_usage
# ---------------------------------------------------------------------------


def test_collect_daily_usage_buckets_by_day_and_model(monkeypatch):
    _, engine = _setup(monkeypatch, _sample_sessions())
    out = token_usage_stats.collect_daily_usage(today=date(2026, 12, 23))
    assert out["start"] == "2025-12-21" and out["end"] == "2026-12-23"
    assert out["days"] == {
        "2026-12-20": [1200, 300],
        "2026-12-23": [800, 200],
        "2026-12-19": [50, 10],
    }
    assert out["models"][0] == ["claude-sonnet-4-5", 1500]
    assert sorted(name for name, _ in out["models"]) == ["claude-sonnet-4-5", "deepseek-v3", "gpt-5"]
    assert all(total > 0 for _, total in out["models"])


def test_collect_daily_usage_without_storage_returns_empty(monkeypatch):
    monkeypatch.setattr(token_usage_stats, "_get_engine", lambda: None)
    out = token_usage_stats.collect_daily_usage(today=date(2026, 12, 23))
    assert out["days"] == {} and out["models"] == []
    assert out["start"] == "2025-12-21" and out["end"] == "2026-12-23"


def test_collect_daily_usage_without_db_falls_back_to_scan(monkeypatch):
    _, engine = _setup(monkeypatch, _sample_sessions())
    monkeypatch.setattr(token_usage_stats, "_get_db", lambda: None)
    out = token_usage_stats.load_daily_usage(today=date(2026, 12, 23))
    assert out["days"]["2026-12-20"] == [1200, 300]


# ---------------------------------------------------------------------------
# 增量统计表
# ---------------------------------------------------------------------------


def test_load_daily_usage_backfills_and_reads_tables(monkeypatch):
    _, engine = _setup(monkeypatch, _sample_sessions())
    out = token_usage_stats.load_daily_usage(today=date(2026, 12, 23))
    assert out["days"] == {
        "2026-12-20": [1200, 300],
        "2026-12-23": [800, 200],
        "2026-12-19": [50, 10],
    }
    # 按模型只取窗口内（2025-12-20 的「未知模型」被排除）
    assert [m[0] for m in out["models"]] == ["claude-sonnet-4-5", "deepseek-v3", "gpt-5"]
    assert out["models"][0] == ["claude-sonnet-4-5", 1500]

    # 二次读取只查统计表，不再读会话消息
    calls = {"n": 0}
    orig = engine.get_full_messages

    def counting(sid):
        calls["n"] += 1
        return orig(sid)

    engine.get_full_messages = counting
    out2 = token_usage_stats.load_daily_usage(today=date(2026, 12, 23))
    assert out2 == out and calls["n"] == 0


def test_record_session_usage_applies_delta_and_undo(monkeypatch):
    sessions = _sample_sessions()
    _, engine = _setup(monkeypatch, sessions)
    token_usage_stats.load_daily_usage(today=date(2026, 12, 23))  # 回填
    s1_msgs = sessions[0][1]
    added = s1_msgs + [
        {
            "role": "assistant",
            "timestamp": "2026-12-23 12:00:00",
            "model_name": "deepseek-v3",
            "token_usage": {"input": 100, "output": 50, "total": 150},
        }
    ]
    token_usage_stats.record_session_usage("s1", added)
    out = token_usage_stats.load_daily_usage(today=date(2026, 12, 23))
    assert out["days"]["2026-12-23"] == [900, 250]
    assert out["models"][1] == ["deepseek-v3", 1150]

    # 撤销：消息列表回到原样 → 差值回退
    token_usage_stats.record_session_usage("s1", s1_msgs)
    out = token_usage_stats.load_daily_usage(today=date(2026, 12, 23))
    assert out["days"]["2026-12-23"] == [800, 200]
    assert out["models"][1] == ["deepseek-v3", 1000]


def test_record_session_deleted_reverts_contribution(monkeypatch):
    _, engine = _setup(monkeypatch, _sample_sessions())
    token_usage_stats.load_daily_usage(today=date(2026, 12, 23))
    token_usage_stats.record_session_deleted("s1")
    out = token_usage_stats.load_daily_usage(today=date(2026, 12, 23))
    assert out["days"] == {}
    assert out["models"] == []


def test_record_before_backfill_is_noop(monkeypatch):
    db, _ = _setup(monkeypatch, _sample_sessions())
    token_usage_stats.record_session_usage("s1", [])
    ok, rows = db.execute_sql("SELECT name FROM sqlite_master WHERE type='table'")
    assert ok and not rows


def test_pending_during_backfill_is_reconciled(monkeypatch):
    _, engine = _setup(monkeypatch, _sample_sessions())
    token_usage_stats._backfilling = True
    token_usage_stats.record_session_usage("s1", [])
    assert "s1" in token_usage_stats._pending_sids
    token_usage_stats._backfilling = False
    out = token_usage_stats.load_daily_usage(today=date(2026, 12, 23))
    assert out["days"]["2026-12-20"] == [1200, 300]
    assert not token_usage_stats._pending_sids
