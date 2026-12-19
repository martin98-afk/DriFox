# -*- coding: utf-8 -*-
"""历史页 Web 页增量刷新回归：状态增量推送 / rows 骨架缓存 / 活动节流 / bridge 传参。"""

from __future__ import annotations

import json
from importlib import import_module
from types import SimpleNamespace

import pytest


def _web():
    return import_module("plugins.history-manager.ui.history_web_page")


def _records():
    return [
        {
            "session_id": "s0",
            "title": "会话 A",
            "project": "项目 P",
            "last_time": "2026-12-20 03:00:00",
            "preview": "预览",
            "pinned": False,
        },
        {
            "session_id": "s1",
            "title": "会话 B",
            "project": "项目 P",
            "last_time": "2026-12-20 02:00:00",
            "preview": "",
            "pinned": False,
        },
    ]


def _make_page(web, current_id="s0"):
    page = SimpleNamespace(
        _tab="history",
        _filter=web._FILTER_ALL,
        _preferences={},
        _member_lookup={},
        _last_states={},
        _rows_cache=None,
        _rows_cache_key=None,
        _rows_cache_records=None,
        _snapshot=lambda: {"session_id": current_id},
        _runtime_states=lambda: {},
        _relative_time=web.HistoryPage._relative_time,
        _branch=web.HistoryPage._branch,
        _dominant_state=web.HistoryPage._dominant_state,
        emitted=[],
    )
    page._history_rows = lambda: web.HistoryPage._history_rows(page)
    page._emit_state_refresh = lambda: web.HistoryPage._emit_state_refresh(page)
    page.emit = lambda event, payload=None: page.emitted.append((event, payload))
    return page


def _api_for(records):
    return lambda cap: {"list": lambda *a: list(records)} if cap == "session.history" else None


def test_history_rows_cache_reused_and_invalidated(monkeypatch):
    """records 未变时复用 rows 骨架（同一批对象）；records 变化后重建。"""
    web = _web()
    records = _records()
    monkeypatch.setattr(web, "_api", _api_for(records))
    page = _make_page(web)
    rows1 = page._history_rows()
    rows2 = page._history_rows()
    assert rows1 is rows2
    assert page._rows_cache is not None

    changed = [dict(records[0], title="改过的标题"), records[1]]
    monkeypatch.setattr(web, "_api", _api_for(changed))
    rows3 = page._history_rows()
    assert rows3 is not rows1
    assert rows3[0]["title"] == "改过的标题"


def test_history_rows_cache_updates_selected_and_state(monkeypatch):
    """缓存命中时就地更新 selected 与运行状态，不重建 rows。"""
    web = _web()
    records = _records()
    monkeypatch.setattr(web, "_api", _api_for(records))
    page = _make_page(web, current_id="s0")
    rows = page._history_rows()
    assert rows[0]["selected"] and not rows[1]["selected"]

    page._snapshot = lambda: {"session_id": "s1"}
    page._runtime_states = lambda: {"s1": "streaming"}
    rows2 = page._history_rows()
    assert rows2 is not rows
    assert rows2[1]["selected"] and not rows2[0]["selected"]
    assert rows2[1]["state"] == "streaming"


def test_state_refresh_emits_incremental_state_only(monkeypatch):
    """状态变化只推变化的行/成员（state 事件），不再重传全量 data。"""
    web = _web()
    records = _records()
    monkeypatch.setattr(web, "_api", _api_for(records))
    page = _make_page(web)
    page._history_rows()
    page._last_states = {}
    page._runtime_states = lambda: {"s1": "streaming"}
    page._emit_state_refresh()
    assert [event for event, _ in page.emitted] == ["state"]
    assert page.emitted[0][1] == {"rows": {"s1": "streaming"}, "members": {}}
    # 缓存里的 rows 同步更新（后续全量刷新不会把状态冲回旧值）
    assert page._rows_cache[0][1]["state"] == "streaming"


def test_state_refresh_falls_back_to_full_data_without_cache(monkeypatch):
    """没有 rows 缓存时退回全量 data 推送。"""
    web = _web()
    records = _records()
    monkeypatch.setattr(web, "_api", _api_for(records))
    page = _make_page(web)
    page._runtime_states = lambda: {"s0": "thinking"}
    page._data = lambda: {"tab": "history", "rows": []}
    page._emit_state_refresh()
    assert [event for event, _ in page.emitted] == ["data"]


def test_state_refresh_ignores_unchanged_states(monkeypatch):
    web = _web()
    records = _records()
    monkeypatch.setattr(web, "_api", _api_for(records))
    page = _make_page(web)
    page._history_rows()
    page._last_states = {"s0": "streaming"}
    page._runtime_states = lambda: {"s0": "streaming"}
    page._emit_state_refresh()
    assert page.emitted == []


def test_on_activity_throttles_instead_of_debounce():
    """连续活动事件只启动一次定时器（节流），不因每次事件重置而无限推迟。"""
    web = _web()
    starts = []
    timer = SimpleNamespace(isActive=lambda: bool(starts), start=lambda: starts.append(1))
    page = SimpleNamespace(_state_timer=timer)
    web.HistoryPage._on_activity(page)
    web.HistoryPage._on_activity(page)
    web.HistoryPage._on_activity(page)
    assert len(starts) == 1


def test_bridge_flush_uses_json_parse():
    """事件下发用 JSON.parse 字符串字面量（Servo 解析对象字面量慢 6 倍）。"""
    mod = import_module("plugins.history-manager.ui.webui.bridge")
    scripts = []
    page = SimpleNamespace(view=object(), run_js=scripts.append)
    bridge = SimpleNamespace(_page=page, _queue={"data": {"rows": [1, 2]}}, _ready=True)
    mod.WebUIBridge._flush_events(bridge)
    assert len(scripts) == 1
    assert "JSON.parse(" in scripts[0]
    assert "__drifoxEvents" in scripts[0]


def test_archive_meta_cached_by_mtime(tmp_path, monkeypatch):
    web = _web()
    web._ARCHIVE_META_CACHE.clear()
    path = tmp_path / "archived.json"
    path.write_text(
        json.dumps(
            {
                "title": "归档标题",
                "last_time": "2026-12-20 01:00:00",
                "messages": [{"role": "user", "content": "你好"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    calls = []
    orig = web.get_message_preview
    monkeypatch.setattr(web, "get_message_preview", lambda msgs: calls.append(1) or orig(msgs))
    meta1 = web.HistoryPage._archive_meta(str(path))
    meta2 = web.HistoryPage._archive_meta(str(path))
    assert meta1 == meta2
    assert meta1["title"] == "归档标题"
    assert len(calls) == 1


def test_relative_time_cached_per_minute(monkeypatch):
    web = _web()
    web._RELATIVE_TIME_CACHE.clear()
    calls = []
    monkeypatch.setattr(web, "format_relative_time", lambda v: calls.append(v) or "1分钟前")
    assert web.HistoryPage._relative_time("2026-12-20 03:00:00") == "1分钟前"
    assert web.HistoryPage._relative_time("2026-12-20 03:00:00") == "1分钟前"
    assert len(calls) == 1
