"""Token 用量聚合回归（个人信息页热力图数据源）。"""

from datetime import date, datetime

from app.utils import token_usage_stats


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


def _patch_engine(monkeypatch, engine):
    monkeypatch.setattr("app.core.conversation.backend.get_session_storage", lambda: engine)


def test_collect_daily_usage_buckets_by_day_and_model(monkeypatch):
    ts_ms = int(datetime(2026, 12, 19, 12, 0, 0).timestamp() * 1000)
    sessions = [
        (
            {"session_id": "s1", "updated_at": "2026-12-20 10:00:00", "message_count": 6},
            [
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
            ],
        ),
        (
            # 窗口内但消息早于起点 → 不记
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
            # updated_at 早于窗口起点 → 整会话跳过（倒序扫描遇早即停）
            {"session_id": "old", "updated_at": "2025-01-01 08:00:00", "message_count": 1},
            [
                {
                    "role": "assistant",
                    "timestamp": "2026-01-01 10:00:00",
                    "token_usage": {"input": 9, "output": 9},
                }
            ],
        ),
    ]
    _patch_engine(monkeypatch, _FakeEngine(sessions))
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
    _patch_engine(monkeypatch, None)
    out = token_usage_stats.collect_daily_usage(today=date(2026, 12, 23))
    assert out["days"] == {} and out["models"] == []
    assert out["start"] == "2025-12-21" and out["end"] == "2026-12-23"


def test_load_daily_usage_caches_and_clear(monkeypatch):
    calls = {"n": 0}

    def fake_collect(today=None, days=None):
        calls["n"] += 1
        return {"start": "s", "end": "e", "days": {}, "models": []}

    monkeypatch.setattr(token_usage_stats, "collect_daily_usage", fake_collect)
    token_usage_stats.clear_cache()
    first = token_usage_stats.load_daily_usage()
    second = token_usage_stats.load_daily_usage()
    assert first is second and calls["n"] == 1
    token_usage_stats.clear_cache()
    assert token_usage_stats.load_daily_usage() is not first and calls["n"] == 2
