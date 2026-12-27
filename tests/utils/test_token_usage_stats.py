"""Token 用量统计回归：全量扫描回退 + 增量统计表（回填 / 增量 / 回退）。"""

import sqlite3
from contextlib import contextmanager
from datetime import date, datetime

import pytest

from plugins.session_storage.utils import token_usage_stats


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

    @contextmanager
    def atomic_write(self):
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            yield self._conn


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
    assert out["models"][0] == ["claude-sonnet-4-5", 1500, 1200, 300]
    assert sorted(m[0] for m in out["models"]) == ["claude-sonnet-4-5", "deepseek-v3", "gpt-5"]
    assert all(m[1] > 0 for m in out["models"])
    # 全部消息缺缓存字段：整段 input 计未命中
    assert out["cache"] == {"read": 0, "write": 0, "uncached": 1200 + 800 + 50}


def test_collect_daily_usage_without_storage_returns_empty(monkeypatch):
    monkeypatch.setattr(token_usage_stats, "_get_engine", lambda: None)
    out = token_usage_stats.collect_daily_usage(today=date(2026, 12, 23))
    assert out["days"] == {} and out["models"] == []
    assert out["cache"] == {"read": 0, "write": 0, "uncached": 0}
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
    assert out["models"][0] == ["claude-sonnet-4-5", 1500, 1200, 300]
    assert out["cache"] == {"read": 0, "write": 0, "uncached": 1200 + 800 + 50}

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
    assert out["models"][1] == ["deepseek-v3", 1150, 900, 250]

    # 撤销：消息列表回到原样 → 差值回退
    token_usage_stats.record_session_usage("s1", s1_msgs)
    out = token_usage_stats.load_daily_usage(today=date(2026, 12, 23))
    assert out["days"]["2026-12-23"] == [800, 200]
    assert out["models"][1] == ["deepseek-v3", 1000, 800, 200]


def test_record_session_deleted_reverts_contribution(monkeypatch):
    _, engine = _setup(monkeypatch, _sample_sessions())
    token_usage_stats.load_daily_usage(today=date(2026, 12, 23))
    token_usage_stats.record_session_deleted("s1")
    out = token_usage_stats.load_daily_usage(today=date(2026, 12, 23))
    assert out["days"] == {}
    assert out["models"] == []
    assert out["cache"] == {"read": 0, "write": 0, "uncached": 0}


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


def test_usage_cache_parts_split_by_semantics():
    # OpenAI 语义：prompt 已含 cache_read → 未命中 = input - read
    assert token_usage_stats._usage_cache_parts({"cache_read": 600, "input_includes_cache": True}, 1000) == (
        600,
        0,
        400,
    )
    # Anthropic 语义：input 与缓存并列，写入 5m+1h 合并
    assert token_usage_stats._usage_cache_parts(
        {"cache_read": 500, "cache_write_5m": 100, "cache_write_1h": 50, "input_includes_cache": False}, 200
    ) == (500, 150, 200)
    # 缺缓存字段的老消息：整段 input 计未命中
    assert token_usage_stats._usage_cache_parts({}, 800) == (0, 0, 800)


def test_collect_daily_usage_cache_and_model_split(monkeypatch):
    msgs = [
        {
            "role": "assistant",
            "timestamp": "2026-12-20 10:00:00",
            "model_name": "m1",
            "token_usage": {
                "input": 1000,
                "output": 200,
                "cache_read": 600,
                "cache_write_5m": 50,
                "cache_write_1h": 0,
                "input_includes_cache": True,
            },
        },
        {
            "role": "assistant",
            "timestamp": "2026-12-20 11:00:00",
            "model_name": "m1",
            "token_usage": {
                "input": 300,
                "output": 100,
                "cache_read": 500,
                "cache_write_5m": 100,
                "cache_write_1h": 50,
                "input_includes_cache": False,
            },
        },
    ]
    sessions = [({"session_id": "s1", "updated_at": "2026-12-20 11:00:00", "message_count": 2}, msgs)]
    _setup(monkeypatch, sessions)
    out = token_usage_stats.collect_daily_usage(today=date(2026, 12, 23))
    assert out["cache"] == {"read": 1100, "write": 200, "uncached": 700}
    assert out["models"] == [["m1", 1600, 1300, 300]]


def test_record_session_usage_updates_cache_delta(monkeypatch):
    sessions = _sample_sessions()
    _, engine = _setup(monkeypatch, sessions)
    token_usage_stats.load_daily_usage(today=date(2026, 12, 23))
    s1_msgs = sessions[0][1] + [
        {
            "role": "assistant",
            "timestamp": "2026-12-23 12:00:00",
            "model_name": "deepseek-v3",
            "token_usage": {"input": 100, "output": 50, "cache_read": 70, "input_includes_cache": True},
        }
    ]
    token_usage_stats.record_session_usage("s1", s1_msgs)
    out = token_usage_stats.load_daily_usage(today=date(2026, 12, 23))
    assert out["cache"] == {"read": 70, "write": 0, "uncached": 2080}
    assert out["models"][1] == ["deepseek-v3", 1150, 900, 250]


def test_old_schema_migrates_and_rebackfills(monkeypatch):
    db, _ = _setup(monkeypatch, _sample_sessions())
    # 模拟 v1 旧表结构 + 旧回填标记 + 旧数据
    db.execute_sql(
        "CREATE TABLE token_usage_daily (day TEXT PRIMARY KEY, "
        "input INTEGER NOT NULL DEFAULT 0, output INTEGER NOT NULL DEFAULT 0)"
    )
    db.execute_sql(
        "CREATE TABLE token_usage_daily_models (day TEXT NOT NULL, model TEXT NOT NULL, "
        "total INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (day, model))"
    )
    db.execute_sql("CREATE TABLE token_usage_sessions (session_id TEXT PRIMARY KEY, contrib TEXT NOT NULL)")
    db.execute_sql("CREATE TABLE token_usage_meta (key TEXT PRIMARY KEY, value TEXT)")
    db.execute_sql("INSERT INTO token_usage_meta(key, value) VALUES('backfilled', '1')")
    db.execute_sql("INSERT INTO token_usage_daily(day, input, output) VALUES('2026-12-20', 999, 999)")

    out = token_usage_stats.load_daily_usage(today=date(2026, 12, 23))
    # 旧值 '1' 不等于当前版本 → 旧数据被清空重建
    assert out["days"]["2026-12-20"] == [1200, 300]
    ok, rows = db.execute_sql(
        "SELECT input, output, total FROM token_usage_daily_models "
        "WHERE day = '2026-12-20' AND model = 'claude-sonnet-4-5'"
    )
    assert ok and rows and rows[0]["input"] == 1200 and rows[0]["output"] == 300 and rows[0]["total"] == 1500
    ok, rows = db.execute_sql(
        "SELECT cache_read, cache_write, uncached_input FROM token_usage_daily WHERE day = '2026-12-20'"
    )
    assert ok and rows and rows[0]["uncached_input"] == 1200


def test_restart_updates_and_deletes_before_first_page_open(monkeypatch):
    sessions = _sample_sessions()
    db, _ = _setup(monkeypatch, sessions)
    today = date(2026, 12, 23)
    assert token_usage_stats.load_daily_usage(today)["days"]["2026-12-23"] == [800, 200]
    token_usage_stats.clear_cache()
    sessions[0][1].append(
        {
            "role": "assistant",
            "timestamp": "2026-12-23 13:15:00",
            "token_usage": {"input": 1000, "output": 55, "cache_read": 999, "input_includes_cache": True},
        }
    )
    token_usage_stats.record_session_usage("s1", sessions[0][1])
    token_usage_stats.clear_cache()  # 两次启动之间从未打开统计页
    actual = token_usage_stats.load_daily_usage(today)
    assert actual["days"]["2026-12-23"] == [1800, 255]
    assert actual["cache"]["read"] == 999
    token_usage_stats.clear_cache()
    sessions.pop(0)
    token_usage_stats.record_session_deleted("s1")
    assert token_usage_stats.load_daily_usage(today)["days"] == {}


def test_backfill_is_atomic_and_retries_after_failure(monkeypatch):
    db, engine = _setup(monkeypatch, _sample_sessions())
    assert token_usage_stats.ensure_backfilled()
    db.execute_sql("UPDATE token_usage_meta SET value='2'")
    db.execute_sql("UPDATE token_usage_daily SET input=123 WHERE day='2026-12-20'")
    token_usage_stats.clear_cache()
    with monkeypatch.context() as patch:
        patch.setattr(engine, "get_sessions_lightweight", lambda **kw: None)
        assert not token_usage_stats.ensure_backfilled()
    assert db.execute_sql(
        "CREATE TRIGGER fail_backfill BEFORE INSERT ON token_usage_sessions "
        "BEGIN SELECT RAISE(ABORT, 'write failed'); END"
    )[0]
    assert not token_usage_stats.ensure_backfilled()
    db.execute_sql("DROP TRIGGER fail_backfill")
    assert db.execute_sql("SELECT input FROM token_usage_daily WHERE day='2026-12-20'")[1][0]["input"] == 123
    assert token_usage_stats.load_daily_usage(date(2026, 12, 23))["days"]["2026-12-20"] == [1200, 300]


def test_unreported_read_does_not_count_as_a_miss(monkeypatch):
    sessions = _sample_sessions()
    _setup(monkeypatch, sessions)
    sessions[0][1].append(
        {
            "role": "assistant",
            "timestamp": "2026-12-23 13:15:00",
            "token_usage": {
                "input": 1000,
                "output": 55,
                "cache_read": 0,
                "cache_reported": False,
                "input_includes_cache": True,
            },
        }
    )
    today = date(2026, 12, 23)
    for read in (token_usage_stats.load_daily_usage, token_usage_stats.collect_daily_usage):
        out = read(today)
        assert out["days"]["2026-12-23"] == [1800, 255]
        assert out["cache"] == {"read": 0, "write": 0, "uncached": 2050, "unknown": 1000}
    token_usage_stats.record_session_usage("s1", sessions[0][1][:-1])
    assert not token_usage_stats.load_daily_usage(today)["cache"].get("unknown")


def test_sqlite_reconciles_missed_callbacks_after_restart(monkeypatch):
    sessions = _sample_sessions()
    db, engine = _setup(monkeypatch, sessions)
    db.execute_sql("CREATE TABLE sessions (session_id TEXT PRIMARY KEY, messages BLOB)")
    db.execute_sql("INSERT INTO sessions VALUES('s1', 'df-log-v1:1')")
    today = date(2026, 12, 23)
    assert token_usage_stats.load_daily_usage(today)["days"]["2026-12-23"] == [800, 200]
    token_usage_stats.clear_cache()
    sessions[0][1].pop(3)
    db.execute_sql("UPDATE sessions SET messages='df-log-v1:2' WHERE session_id='s1'")
    assert "2026-12-23" not in token_usage_stats.load_daily_usage(today)["days"]
    db.execute_sql("DELETE FROM sessions WHERE session_id='s1'")
    sessions.pop(0)
    assert not token_usage_stats.load_daily_usage(today)["days"]


def test_sqlite_read_failure_preserves_previous_totals_until_recovered(monkeypatch):
    sessions = _sample_sessions()[:1]
    db, engine = _setup(monkeypatch, sessions)
    db.execute_sql("CREATE TABLE sessions (session_id TEXT PRIMARY KEY, messages BLOB)")
    db.execute_sql("INSERT INTO sessions VALUES('s1', 'df-log-v1:1')")
    today = date(2026, 12, 23)
    old = token_usage_stats.load_daily_usage(today)
    engine.id = "sqlite"
    engine.get_full_session = lambda sid: None
    engine.get_full_messages = lambda sid: []
    db.execute_sql("UPDATE sessions SET messages='df-log-v1:2'")
    stale = token_usage_stats.load_daily_usage(today)
    assert stale["days"] == old["days"] and stale["stale"]
    assert db.execute_sql("SELECT session_id FROM token_usage_dirty")[1]
    engine.get_full_session = lambda sid: {"messages": sessions[0][1]}
    assert token_usage_stats.load_daily_usage(today) == old
    assert not db.execute_sql("SELECT session_id FROM token_usage_dirty")[1]
    db.execute_sql("DELETE FROM sessions")
    engine.get_full_session = lambda sid: None
    assert token_usage_stats.load_daily_usage(today)["days"] == {}


def test_storage_not_ready_cannot_stamp_an_empty_upgrade(monkeypatch):
    db, engine = _setup(monkeypatch, _sample_sessions())
    today = date(2026, 12, 23)
    old = token_usage_stats.load_daily_usage(today)
    db.execute_sql("UPDATE token_usage_meta SET value='2'")
    token_usage_stats.clear_cache()
    engine.is_initialized = False
    engine.get_sessions_lightweight = lambda **kwargs: []
    assert token_usage_stats.load_daily_usage(today)["days"] == old["days"]
    engine.is_initialized = True
    engine.id = "__builtin_noop__"
    assert not token_usage_stats.ensure_backfilled()
    assert db.execute_sql("SELECT value FROM token_usage_meta")[1][0]["value"] == "2"


def test_second_reader_cannot_count_the_same_pending_update_twice(monkeypatch):
    sessions = _sample_sessions()[:1]
    db, _ = _setup(monkeypatch, sessions)
    db.execute_sql("CREATE TABLE sessions (session_id TEXT PRIMARY KEY, messages BLOB)")
    today = date(2026, 12, 23)
    assert token_usage_stats.ensure_backfilled()
    db.execute_sql("INSERT INTO sessions VALUES('s1', 'df-log-v1:1')")
    older = sessions[0][1].copy()
    sessions[0][1].pop(3)
    read = token_usage_stats._read_contribution

    def concurrent_read(db, engine, sid):
        new = read(db, engine, sid)
        # 另一个进程在本进程读完、提交之前先完成补算。
        with db.atomic_write() as conn:
            conn.execute("DELETE FROM token_usage_dirty WHERE session_id=?", (sid,))
            old = token_usage_stats._load_contrib(conn, sid)
            for sql, params in token_usage_stats._session_delta(sid, old, new):
                conn.execute(sql, params)
        return new

    monkeypatch.setattr(token_usage_stats, "_read_contribution", concurrent_read)
    assert token_usage_stats.ensure_backfilled()
    token_usage_stats.record_session_usage("s1", older)
    assert db.execute_sql("SELECT input FROM token_usage_daily WHERE day='2026-12-23'")[1] == [{"input": 0}]
    assert "2026-12-23" not in token_usage_stats.load_daily_usage(today)["days"]


def test_mixed_day_formats_keep_timestamp_precedence_and_cache_totals():
    def message(stamp, local_day, usage):
        return {
            "role": "assistant",
            "model_name": "  A  ",
            "timestamp": stamp,
            "ts_ms": int(datetime(2026, 12, local_day, 12).timestamp() * 1000),
            "token_usage": {"input": 50, "output": 5, **usage},
        }

    messages = [
        message("2026-12-20 11:00:00", 21, {"cache_read": 20, "input_includes_cache": True}),
        message("2026-02-31", 21, {"cache_reported": False}),
        message("2026-12-20T20:01:00", 21, {"cache_write_5m": 10, "input_includes_cache": False}),
        message("2026-02-31", 20, {}),
        message(None, 21, {"estimated": True}),
    ]
    assert token_usage_stats._contribution(messages) == {
        "days": {"2026-12-20": [150, 15], "2026-12-21": [50, 5]},
        "cache": {"2026-12-20": [20, 10, 130, 0], "2026-12-21": [0, 0, 0, 50]},
        "models": {"2026-12-20": {"A": [150, 15]}, "2026-12-21": {"A": [50, 5]}},
    }
