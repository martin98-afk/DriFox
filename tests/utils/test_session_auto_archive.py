# -*- coding: utf-8 -*-
"""闲置会话自动归档选择规则测试。"""

from datetime import datetime

from plugins.session_storage.utils.session_auto_archive import (
    parse_activity_time,
    resolve_auto_archive_days,
    select_auto_archive_sessions,
)

NOW = datetime(2026, 6, 1, 12, 0, 0).timestamp()


def _session(sid, last_time="2026-05-01 00:00:00", **overrides):
    record = {
        "session_id": sid,
        "title": sid,
        "last_time": last_time,
        "message_count": 3,
        "pinned": False,
    }
    record.update(overrides)
    return record


def test_resolve_auto_archive_days():
    assert resolve_auto_archive_days("7") == 7
    assert resolve_auto_archive_days("14") == 14
    assert resolve_auto_archive_days("30") == 30
    assert resolve_auto_archive_days(7) == 7
    assert resolve_auto_archive_days("off") is None
    assert resolve_auto_archive_days("") is None
    assert resolve_auto_archive_days("abc") is None
    assert resolve_auto_archive_days(None) is None
    assert resolve_auto_archive_days(0) is None
    assert resolve_auto_archive_days(True) is None


def test_parse_activity_time_variants():
    assert parse_activity_time("2026-05-01 00:00:00") is not None
    assert parse_activity_time("2026-05-01T00:00:00") is not None
    assert parse_activity_time("2026-05-01T00:00:00.123Z") is not None
    assert parse_activity_time("2026-05-01") is not None
    assert parse_activity_time("") is None
    assert parse_activity_time(None) is None
    assert parse_activity_time("不在时间") is None


def test_selects_only_idle_sessions():
    sessions = [
        _session("old", "2026-05-01 00:00:00"),
        _session("fresh", "2026-05-31 00:00:00"),
        _session("pinned", "2026-05-01 00:00:00", pinned=True),
        _session("empty", "2026-05-01 00:00:00", message_count=0),
        _session("team", "2026-05-01 00:00:00", team_run_id="run-1"),
        _session("running", "2026-05-01 00:00:00"),
        _session("current", "2026-05-01 00:00:00"),
        _session("badtime", last_time="", saved_at=""),
        _session("saved_fallback", last_time="", saved_at="2026-04-01 00:00:00"),
    ]
    got = select_auto_archive_sessions(
        sessions,
        now=NOW,
        days=7,
        exclude_ids={"current"},
        streaming_ids={"running"},
    )
    assert got == ["old", "saved_fallback"]


def test_cutoff_boundary_is_strict():
    # days=7 → cutoff = 2026-05-25 12:00:00；正好等于 cutoff 不归档，早 1 秒才归档
    sessions = [
        _session("exact", "2026-05-25 12:00:00"),
        _session("just_before", "2026-05-25 11:59:59"),
    ]
    got = select_auto_archive_sessions(sessions, now=NOW, days=7)
    assert got == ["just_before"]


def test_days_non_positive_returns_empty():
    sessions = [_session("old")]
    assert select_auto_archive_sessions(sessions, now=NOW, days=0) == []
    assert select_auto_archive_sessions(sessions, now=NOW, days=-1) == []
