# -*- coding: utf-8 -*-
"""置顶/非置顶拆分纯函数测试（不依赖 Qt 实例）"""

from collections import OrderedDict
from importlib import import_module

from tests.widgets.history_web_harness import history as history


def _load_module():
    return import_module("plugins.history-manager.ui.history_card")


def test_preview_exports_keep_the_sdk_contract():
    from drifox_zero.sdk import format_relative_time, get_message_preview

    module = _load_module()
    assert module.format_relative_time is format_relative_time
    assert module.get_message_preview is get_message_preview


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


def test_group_dates_are_local_to_each_history_refresh(history, monkeypatch):
    """相同时间戳按分钟缓存，不跨刷新桶复用。历史与归档顺序、时间和选中行均须正确。"""
    web = history.web
    calls = []
    clock = [60]
    monkeypatch.setattr(web, "_RELATIVE_TIME_CACHE", OrderedDict())
    monkeypatch.setattr(web, "time", type("Clock", (), {"time": lambda: clock[0]}))
    monkeypatch.setattr(web, "format_relative_time", lambda stamp: calls.append(stamp) or stamp[:4] + "年")
    older, newer = "2000-03-01 11:10:00", "2002-03-01 11:10:00"
    rows = [
        {"session_id": sid, "last_time": stamp, "path": sid + ".jsonl.zst"}
        for sid, stamp in (("b", newer), ("c", newer), ("a", older))
    ]
    history.refresh(rows, "c")
    assert calls == [newer, older]
    assert history.js("state.rows.map(r=>[r.id,r.meta,r.selected])") == [
        ["b", "2002年", False],
        ["c", "2002年", True],
        ["a", "2000年", False],
    ]
    calls.clear()
    clock[0] += 60
    history.records[:] = [rows[2], rows[0], rows[1]]
    history.emit("data", history.page.rpc_switch_tab("archived"))
    assert calls == [older, newer]
    assert history.js("list.items.filter(r=>r.kind==='archived').map(r=>[r.path,r.meta])") == [
        ["a.jsonl.zst", "2000年"],
        ["b.jsonl.zst", "2002年"],
        ["c.jsonl.zst", "2002年"],
    ]


def test_pinned_sessions_have_one_current_row_and_reappear_if_collapsed(history):
    history.refresh([{"session_id": sid, "pinned": sid != "b"} for sid in ("c", "b", "a")], "a")
    assert history.js("list.items.filter(r=>r.zone==='pins').map(r=>r.id)") == ["c", "a"]
    assert history.js("list.items.filter(r=>r.selected).map(r=>r.id)") == ["a"]
    assert history.js("list.items.filter(r=>r.zone==='recent').map(r=>r.id)") == ["b"]
    history.js("toggleSectionFold('pins')")
    assert history.js("list.items.filter(r=>r.zone==='recent').map(r=>r.id)") == ["c", "b", "a"]
    assert history.js("list.items.filter(r=>r.selected).map(r=>r.id)") == ["a"]


def test_search_reuses_syllables_for_full_spelling_and_initials(monkeypatch):
    import pypinyin as pinyin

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


def test_search_does_not_reuse_stale_spelling_after_rename():
    match = _load_module()._matches_search
    session = {"title": "归档", "session_id": "s1"}
    cache = {}
    assert match(session, "gui dang", cache)
    session["title"] = "会议"
    assert not match(session, "gui dang", cache)
    assert match(session, "hui yi", cache)


def test_search_uses_projected_text_for_non_string_fields():
    match = _load_module()._matches_search
    assert match({"title": ("会议",), "preview": None}, "会议")
    assert match({"title": None, "preview": ("预览",)}, "预览")
    assert not match({"title": None, "preview": None}, "none")
