# -*- coding: utf-8 -*-
"""置顶/非置顶拆分纯函数测试（不依赖 Qt 实例）"""

import importlib.util
import sys
from pathlib import Path

_MODULE = Path(__file__).resolve().parents[2] / "plugins" / "history-manager" / "ui" / "history_card.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("history_card_mod", str(_MODULE))
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("history_card_mod", mod)
    spec.loader.exec_module(mod)
    return mod


def _entry(i, sid, pinned=False, last_time="2026-09-12 00:00:00"):
    return (i, {"session_id": sid, "pinned": pinned, "last_time": last_time})


def test_split_moves_pinned_out_and_sorts_by_last_time():
    mod = _load_module()
    entries = [
        _entry(0, "a", pinned=True, last_time="2026-09-10 00:00:00"),
        _entry(1, "b"),
        _entry(2, "c", pinned=True, last_time="2026-09-11 00:00:00"),
    ]
    pinned, rest = mod.split_pinned_entries(entries)
    assert [s["session_id"] for _, s in pinned] == ["c", "a"]  # last_time 降序
    assert [s["session_id"] for _, s in rest] == ["b"]  # 保持相对顺序


def test_split_excludes_current_index():
    mod = _load_module()
    entries = [_entry(0, "a", pinned=True), _entry(1, "b", pinned=True)]
    pinned, rest = mod.split_pinned_entries(entries, exclude_index=0)
    assert [s["session_id"] for _, s in pinned] == ["b"]
    assert len(rest) == 1  # 被排除项落入 rest（当前会话区单独渲染）


def test_split_defaults_pinned_false():
    mod = _load_module()
    entries = [(0, {"session_id": "a", "last_time": "t"})]  # 无 pinned 字段
    pinned, rest = mod.split_pinned_entries(entries)
    assert pinned == [] and len(rest) == 1


def test_split_empty():
    mod = _load_module()
    assert mod.split_pinned_entries([]) == ([], [])


def test_group_dates_are_local_to_each_history_refresh(qtbot, monkeypatch):
    mod = _load_module()
    card = mod.HistoryCard()
    qtbot.addWidget(card)
    calls = []
    classify = card._get_date_category
    monkeypatch.setattr(card, "_get_date_category", lambda stamp: calls.append(stamp) or classify(stamp))
    card._all_history = [
        _entry(0, "a", last_time="2000-03-01 11:10:00")[1],
        _entry(1, "b", last_time="2002-03-01 11:10:00")[1],
        _entry(2, "c", last_time="2002-03-01 12:00:00")[1],
    ]
    card._current_index = 2
    card._prepare_history_render_queue()
    assert len(calls) == 2
    assert [item[1:] for item in card._render_queue if item[0] == "header"] == [("2002年", 2), ("2000年", 1)]
    assert [item[2:] for item in card._render_queue if item[0] == "session"] == [(1, False), (2, True), (0, False)]
    calls.clear()
    card._render_queue.clear()
    card._archived_sessions = [{"saved_at": row["last_time"], "path": row["session_id"]} for row in card._all_history]
    card._prepare_archived_render_queue()
    assert len(calls) == 2
    assert [item[1]["path"] for item in card._render_queue if item[0] == "archived"] == ["a", "b", "c"]


def test_search_reuses_syllables_for_full_spelling_and_initials(monkeypatch):
    import pytest

    pinyin = pytest.importorskip("pypinyin")
    match = _load_module()._matches_search
    calls = []
    original = pinyin.lazy_pinyin
    monkeypatch.setattr(pinyin, "lazy_pinyin", lambda text: calls.append(text) or original(text))
    session = {"title": "归档", "preview": "历史记录", "session_id": "s1"}
    cache = {}
    assert match(session, "lsjl", cache)
    assert match(session, "GUI DANG", cache)
    assert not match(session, "missing", cache)
    assert calls == ["归档", "历史记录"]
