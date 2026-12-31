# -*- coding: utf-8 -*-
"""历史页 Web 页增量刷新回归：状态增量推送 / rows 骨架缓存 / 活动节流 / bridge 传参。"""

from __future__ import annotations

import json
import time
from importlib import import_module
from pathlib import Path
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


@pytest.mark.parametrize(
    ("project", "expected_ids"),
    [(None, ["leader-1", "member-1", "session-2"]), ("项目 Q", ["hidden"])],
)
def test_history_content_search_scopes_to_visible_session_and_team_member_ids(monkeypatch, project, expected_ids):
    web = _web()
    records = [
        {
            "session_id": "leader-1",
            "team_run_id": "run-1",
            "team_name": "团队",
            "title": "领导会话",
            "project": "项目 P",
            "members": [{"session_id": "member-1", "agent_name": "成员"}],
        },
        {"session_id": "session-2", "title": "普通会话", "project": "项目 P"},
        {"session_id": "hidden", "title": "隐藏会话", "project": "项目 Q"},
    ]
    captured = {}

    def api_for(cap):
        if cap != "session.history":
            return None
        return {
            "list": lambda *args: records,
            "temp_sessions": lambda: [{"session_id": "temp"}],
            "search_content": lambda query, **kwargs: captured.update(query=query, **kwargs) or [],
        }

    monkeypatch.setattr(web, "_api", api_for)
    page = _make_page(web)
    from plugins.foundation.capabilities.ui_core import _task_background
    from drifox_zero.capabilities.registry import CapabilityRegistry

    reg = CapabilityRegistry()
    reg.register("task.background", _task_background, surface="ui")
    page._content_search_pool = reg.build_pool(
        plugin="history-manager", host=None, surface="ui", declared={"task.background"}
    ).branch("task.background")
    page._preferences = {"hidden": ["项目 Q"]}
    # 显式筛选单个项目时，以用户本次选择为准。
    page._filter = project or web._FILTER_ALL

    started = web.HistoryPage.rpc_search_content(page, "rare phrase")
    assert started["done"] is False
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        result = web.HistoryPage.rpc_search_content(page, request_id=started["request_id"])
        if result["done"]:
            break
        time.sleep(0.01)

    assert result == {"done": True, "results": []}
    assert {key: value for key, value in captured.items() if key != "is_cancelled"} == {
        "query": "rare phrase",
        "session_ids": expected_ids,
        "limit": 100,
    }
    assert callable(captured["is_cancelled"])
    reg.clear()


def test_remote_thread_visible_before_first_persist_and_merged_after_finish(monkeypatch):
    web = _web()
    records = _records()
    states = {}
    calls = []

    def opened(*, window_id, metadata_only):
        calls.append((window_id, metadata_only))
        return [
            dict(session_id="bg", thread=True, title="手机首问", project="项目 P", empty=True),
            dict(session_id="draft", thread=True, title="未发送", empty=True),
            dict(session_id="other", title="内部任务"),
        ]

    def api(cap):
        if cap == "session.list":
            return opened
        return _api_for(records)(cap)

    monkeypatch.setattr(web, "_api", api)
    page = _make_page(web)
    page.context = {}
    page._snapshot = lambda: {"session_id": "s0", "window_id": "w0"}
    page._runtime_states = lambda ended=None: dict(states)
    page._project_names = lambda: ["项目 P"]
    page._data = lambda: web.HistoryPage._data(page)
    page.refresh = lambda: web.HistoryPage.refresh(page)
    page.refresh()
    assert not calls
    states.update(bg="streaming", other="streaming")
    web.HistoryPage._on_activity(page, {"session_id": "bg", "state": "streaming"})
    rows = page._rows_cache[0]
    assert [r["session_id"] for r in rows] == ["bg", "s0", "s1"]
    assert rows[0]["state"] == "streaming" and rows[0]["title"] == "手机首问"
    assert rows[1]["selected"] and not rows[0]["selected"]
    assert page.emitted[-1][0] == "delta" and page.emitted[-1][1]["fronts"][0]["row"]["id"] == "bg"
    for _ in range(5):
        page._emit_state_refresh()
    assert calls == [("w0", True)]
    assert len(records) == 2

    # 终态早于数据库写入。先保留原行和未读，落盘后使用正式标题且不能重复。
    states.clear()
    web.HistoryPage._on_activity(page, {"session_id": "bg", "state": ""})
    assert page._rows_cache[0][0]["unread"]
    records.insert(0, dict(session_id="bg", title="正式标题", project="项目 P", last_user_ts="2026-12-31 00:01:00"))
    page.refresh()
    rows = page._rows_cache[0]
    assert [r["session_id"] for r in rows] == ["bg", "s0", "s1"]
    assert rows[0]["title"] == "正式标题" and rows[0]["unread"]
    assert not page._thread_rows


def test_remote_threads_concurrent_completion_and_missing_save(monkeypatch):
    web = _web()
    page = _make_page(web)
    clock = [1.0]
    monkeypatch.setattr(web.time, "monotonic", lambda: clock[0])
    threads = [dict(session_id=sid, thread=True, title=sid) for sid in ("a", "b", "c")]
    monkeypatch.setattr(web, "_api", lambda cap: lambda **kw: threads)
    snapshot = {"window_id": "w0", "session_id": "s0"}
    # c 在侧栏收到第一次刷新前已经结束，最终保存还没完成。
    page._pending_finished = {"c"}
    rows = web._with_running_threads(page, [], snapshot, {"a": "streaming", "b": "question"})
    assert [r["session_id"] for r in rows] == ["c", "b", "a"]
    page._pending_finished.clear()
    page._known_ids = {"a", "b", "c"}
    page._unread = {"b", "c"}
    recorded = [{"session_id": "c", "title": "已保存"}]
    rows = web._with_running_threads(page, recorded, snapshot, {"a": "streaming"})
    assert [r["session_id"] for r in rows] == ["b", "a", "c"]
    clock[0] += 6
    rows = web._with_running_threads(page, recorded, snapshot, {"a": "streaming"})
    assert [r["session_id"] for r in rows] == ["a", "c"]
    assert page._unread == {"c"}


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


def test_row_time_uses_last_user_trigger_and_ignores_last_time_only_change(monkeypatch):
    web = _web()
    records = _records()
    records[0]["last_user_ts"] = "2026-12-20 03:00:00"
    records[0]["last_time"] = "2026-12-20 03:05:00"
    page = _make_page(web)
    page.context = {}
    page._project_names = lambda: []
    page._data = lambda: web.HistoryPage._data(page)
    page.refresh = lambda: web.HistoryPage.refresh(page)
    monkeypatch.setattr(web, "_api", _api_for(records))
    page._relative_time = lambda t: f"t:{t}"
    page.refresh()
    assert page._rows_cache[0][0]["meta"] == "t:2026-12-20 03:00:00"
    records[0] = dict(records[0], last_time="2026-12-20 03:10:00")
    page.refresh()
    assert page._rows_cache[0][0]["meta"] == "t:2026-12-20 03:00:00"
    assert len(page.emitted) == 1


def test_relative_time_cached_per_minute(monkeypatch):
    web = _web()
    web._RELATIVE_TIME_CACHE.clear()
    calls = []
    monkeypatch.setattr(web, "format_relative_time", lambda v: calls.append(v) or "1分钟前")
    assert web.HistoryPage._relative_time("2026-12-20 03:00:00") == "1分钟前"
    assert web.HistoryPage._relative_time("2026-12-20 03:00:00") == "1分钟前"
    assert len(calls) == 1


def test_minute_rollover_only_updates_changed_labels(monkeypatch):
    web = _web()
    records = _records()
    page = _make_page(web)
    page.context = {}
    page._project_names = lambda: []
    page._data = lambda: web.HistoryPage._data(page)
    page.refresh = lambda: web.HistoryPage.refresh(page)
    monkeypatch.setattr(web, "_api", _api_for(records))
    minute = [3]
    monkeypatch.setattr(web.time, "time", lambda: minute[0] * 60)
    page._relative_time = lambda t: f"{minute[0]}分钟前" if t == records[0]["last_time"] else "昨天"
    page.refresh()
    minute[0] += 1
    page.refresh()
    delta = page.emitted[-1][1]
    assert set(delta["edits"]) == {"s0"}
    assert delta["edits"]["s0"] == {"meta": "4分钟前"}
    page.refresh()
    assert len(page.emitted) == 2


def test_unread_marked_for_finished_background_session_and_cleared_when_viewed(monkeypatch):
    """后台会话从运行态结束→标未读；它成为当前会话后（展开/点击）自动清除。"""
    web = _web()
    records = _records()
    monkeypatch.setattr(web, "_api", _api_for(records))
    page = _make_page(web, current_id="s0")
    page._last_states = {"s1": "streaming"}
    rows = page._history_rows()
    assert rows[1]["unread"] is True
    assert rows[0]["unread"] is False
    assert "s1" in page._unread

    # 切换到 s1（点击阅读）：当前会话清未读并重建行
    page._snapshot = lambda: {"session_id": "s1"}
    page._runtime_states = lambda: {}
    rows = page._history_rows()
    assert rows[1]["unread"] is False
    assert "s1" not in page._unread


def test_rpc_select_clears_unread_immediately(monkeypatch):
    web = _web()
    calls = []
    mapping = {"session.manage": {"select": lambda sid: calls.append(sid) or True}}
    monkeypatch.setattr(web, "_api", lambda cap: mapping.get(cap))
    page = SimpleNamespace(_result=web.HistoryPage._result, _unread={"s1"}, _member_lookup={})
    assert web.HistoryPage.rpc_select(page, "s1") == {"ok": True}
    assert calls == ["s1"]
    assert "s1" not in page._unread


def test_rpc_select_forwards_message_locator(monkeypatch):
    web = _web()
    calls = []
    mapping = {"session.manage": {"select": lambda sid, **kwargs: calls.append((sid, kwargs)) or True}}
    monkeypatch.setattr(web, "_api", lambda cap: mapping.get(cap))
    page = SimpleNamespace(_result=web.HistoryPage._result, _unread=set(), _member_lookup={})
    assert web.HistoryPage.rpc_select(page, "s1", "msg-42") == {"ok": True}
    assert calls == [("s1", {"message_id": "msg-42"})]


def test_data_rev_changes_only_when_visible_rows_change(monkeypatch):
    web = _web()
    records = _records()
    monkeypatch.setattr(web, "_api", _api_for(records))
    page = _make_page(web)
    page.context = {}
    page._project_names = lambda: []
    page._data = lambda: web.HistoryPage._data(page)
    page._refresh = lambda: web.HistoryPage.refresh(page)
    page.emitted = []
    page.refresh = page._refresh
    page.refresh()
    rev1 = page.emitted[-1][1]["rev"]
    page.refresh()  # 无变化：不重复 emit
    assert len(page.emitted) == 1

    changed = [dict(records[0], title="改过的标题"), records[1]]
    monkeypatch.setattr(web, "_api", _api_for(changed))
    page.refresh()
    assert len(page.emitted) == 2
    assert page.emitted[-1][1]["rev"] > rev1


def test_rpc_data_discards_queued_stale_data():
    """rpc_data 返回最新快照后，bridge 队列里更早的 data 必须丢弃（新建会话时
    refresh 入队的旧 rev 若随后到达，会把列表顺序/选中态冲回去）。"""
    web = _web()
    discarded = []
    bridge = SimpleNamespace(discard=lambda event: discarded.append(event))
    page = SimpleNamespace(_data=lambda: {"rev": 7, "rows": []}, _bridge=bridge)
    result = web.HistoryPage.rpc_data(page)
    assert result == {"rev": 7, "rows": []}
    assert discarded == ["data"], "队列里的旧 data 事件必须被丢弃"
    assert page.__dict__["_last_emitted_rev"] == 7


def test_rpc_data_without_bridge_is_safe():
    """无 bridge（裸对象/未挂载）时 rpc_data 照常返回。"""
    web = _web()
    page = SimpleNamespace(_data=lambda: {"rev": 1, "rows": []})
    assert web.HistoryPage.rpc_data(page)["rev"] == 1
    assert page.__dict__["_last_emitted_rev"] == 1


def test_bridge_discard_drops_pending_event():
    mod = import_module("plugins.history-manager.ui.webui.bridge")
    bridge = SimpleNamespace(_queue={"data": {"rev": 1}, "state": {"rows": {}}})
    mod.WebUIBridge.discard(bridge, "data")
    assert bridge._queue == {"state": {"rows": {}}}
    mod.WebUIBridge.discard(bridge, "data")  # 幂等


def test_view_apply_skips_stale_rev():
    """前端 apply 只接受严格更新的 rev：更旧快照（rpc 返回值与事件乱序迟到）跳过。"""
    ui_dir = Path(__file__).resolve().parents[2] / "plugins" / "history-manager" / "ui"
    js = (ui_dir / "view.js").read_text(encoding="utf-8")
    assert "state.rev != null && data.rev <= state.rev && state.rows" in js
    assert "data.rev === state.rev" not in js


def test_runtime_states_ignores_ended_window_state_but_keeps_activity_table(monkeypatch):
    """活动表已移出的会话：窗口 _ai_state 残留不采信；活动表非空仍覆盖（权威）。"""
    web = _web()
    act = {
        "sessions": lambda: [
            {"session_id": "ended", "state": "streaming"},
            {"session_id": "cur", "state": "streaming"},
        ],
        "states": lambda: {"cur": "question", "bg": "streaming"},
    }
    monkeypatch.setattr(web, "_api", lambda cap: act if cap == "conversation.activity" else None)
    assert web.HistoryPage._runtime_states({"ended"}) == {"cur": "question", "bg": "streaming"}
    assert web.HistoryPage._runtime_states() == {
        "ended": "streaming",
        "cur": "question",
        "bg": "streaming",
    }


def test_ended_activity_clears_stale_window_state(monkeypatch):
    """会话结束（活动表回调 state=""）后窗口 _ai_state 尚未复位时，状态刷新必须
    当轮把运行标记清掉并标未读，而不是等下一次全量刷新。"""
    web = _web()
    records = _records()
    act = {
        "sessions": lambda: [{"session_id": "s1", "state": "streaming"}],  # 窗口级残留
        "states": lambda: {},  # 活动表已移出
    }

    def api(cap):
        if cap == "conversation.activity":
            return act
        return _api_for(records)(cap)

    monkeypatch.setattr(web, "_api", api)
    page = _make_page(web, current_id="s0")
    page._state_timer = SimpleNamespace(isActive=lambda: True, start=lambda: None)
    page._runtime_states = lambda ended=None: web.HistoryPage._runtime_states(ended)
    page._on_activity = lambda payload=None: web.HistoryPage._on_activity(page, payload)

    rows = page._history_rows()
    assert rows[1]["state"] == "streaming"
    page.emitted.clear()

    page._on_activity({"session_id": "s1", "state": ""})
    assert "s1" in page.__dict__["_ended_sids"]
    web.HistoryPage._emit_state_refresh(page)

    assert page._rows_cache[0][1]["state"] == "", "结束态应在本轮清掉（不被窗口残留粘住）"
    patches = [payload for event, payload in page.emitted if event == "state"]
    assert patches, "结束态变化应推 state 增量"
    assert patches[-1]["rows"].get("s1") == ""
    assert patches[-1]["unreadRows"].get("s1") is True

    # 重新开始：非空状态回调解除 ended，窗口/活动表状态恢复生效
    page._on_activity({"session_id": "s1", "state": "streaming"})
    assert "s1" not in page.__dict__["_ended_sids"]
    assert page._runtime_states().get("s1") == "streaming"


def test_state_changes_do_not_bump_rev(monkeypatch):
    """状态/未读变化走 state 增量，不驱动 rev（不再触发全量 data 重传）。"""
    web = _web()
    records = _records()
    monkeypatch.setattr(web, "_api", _api_for(records))
    page = _make_page(web, current_id="s0")
    page._runtime_states = lambda: {"s1": "streaming"}
    page._history_rows()
    version = page._rows_version
    page._runtime_states = lambda: {}
    rows = page._history_rows()
    assert page._rows_version == version, "状态变化不应 bump rows_version"
    assert rows[1]["state"] == ""


def test_state_patch_diff_uses_pushed_baseline(monkeypatch):
    """_history_rows 静默同步 rows 缓存后，增量仍按推送基线发出（不吞状态）。"""
    web = _web()
    records = _records()
    monkeypatch.setattr(web, "_api", _api_for(records))
    page = _make_page(web, current_id="s0")
    page._runtime_states = lambda: {"s1": "streaming"}
    page._history_rows()
    web._mark_pushed_state(page)  # 全量 data 已下发：基线 = s1 streaming
    page.emitted.clear()

    # 结束：refresh 先跑 _history_rows（缓存命中，rows 静默变 ""），再 _emit_state_refresh
    page._runtime_states = lambda: {}
    page._history_rows()
    assert page._rows_cache[0][1]["state"] == ""
    assert page.emitted == []
    page._emit_state_refresh()
    patches = [payload for event, payload in page.emitted if event == "state"]
    assert patches == [{"rows": {"s1": ""}, "members": {}, "unreadRows": {"s1": True}}]
    # 再次调用幂等：基线已对齐，不再重复发
    page.emitted.clear()
    page._emit_state_refresh()
    assert page.emitted == []


def test_end_activity_refreshes_immediately_without_timer(monkeypatch):
    """结束回调（state=""）不等 120ms 节流窗口立即补发；普通状态仍走定时器。"""
    web = _web()
    records = _records()
    monkeypatch.setattr(web, "_api", _api_for(records))
    page = _make_page(web, current_id="s0")
    starts = []
    page._state_timer = SimpleNamespace(isActive=lambda: False, start=lambda: starts.append(1))
    page._runtime_states = lambda ended=None: {}
    page._on_activity = lambda payload=None: web.HistoryPage._on_activity(page, payload)
    page._history_rows()
    page.emitted.clear()

    page._on_activity({"session_id": "s1", "state": "streaming"})
    assert starts == [1], "普通状态回调走节流定时器"
    page._on_activity({"session_id": "s1", "state": ""})
    assert starts == [1], "结束回调不依赖定时器"
    assert page.emitted and page.emitted[-1][0] == "state"


def test_hidden_page_skips_state_refresh(monkeypatch):
    """隐藏页（双实例之一）不跑状态刷新/定时器，只记脏标记等 showEvent 补刷。"""
    web = _web()
    page = _make_page(web)
    starts = []
    page._state_timer = SimpleNamespace(isActive=lambda: False, start=lambda: starts.append(1))
    page.isVisible = lambda: False
    page._on_activity = lambda payload=None: web.HistoryPage._on_activity(page, payload)
    page._on_activity({"session_id": "s1", "state": "streaming"})
    assert starts == []
    assert page.__dict__.get("_state_dirty") is True
    page.emitted.clear()
    page._emit_state_refresh()
    assert page.emitted == []


def test_bridge_emit_merges_state_patches():
    mod = import_module("plugins.history-manager.ui.webui.bridge")
    bridge = SimpleNamespace(_queue={}, _ready=False)
    mod.WebUIBridge.emit(bridge, "state", {"rows": {"a": "streaming", "b": "streaming"}, "members": {}})
    mod.WebUIBridge.emit(bridge, "state", {"rows": {"b": "", "c": "thinking"}, "members": {"m": ""}})
    merged = bridge._queue["state"]
    assert merged["rows"] == {"a": "streaming", "b": "", "c": "thinking"}
    assert merged["members"] == {"m": ""}


def test_release_activity_subscriptions_calls_handles():
    web = _web()
    called = []
    page = SimpleNamespace(
        _activity_subscribed=True,
        _states_subscribed=True,
        _unsub_activity=lambda: called.append("activity"),
        _unsub_states=lambda: called.append("states"),
    )
    web.HistoryPage._release_activity_subscriptions(page)
    assert sorted(called) == ["activity", "states"]
    assert page._activity_subscribed is False
    assert page._states_subscribed is False
    assert "_unsub_activity" not in page.__dict__


def test_subscribe_returns_unsubscribe_handle():
    from plugins.session_events import activity_feed
    from plugins.qt_frontend.capabilities import conversation as ui_core

    from drifox_zero.capabilities.registry import CapabilityRegistry

    received = []
    reg = CapabilityRegistry()
    reg.register("conversation.activity", ui_core._conversation_activity, surface="ui")
    pool = reg.build_pool(plugin="test-sub", surface="ui", host=None, declared={"conversation.activity"})
    handle = pool["conversation.activity"]["subscribe"](received.append)
    assert callable(handle)
    try:
        activity_feed.activity_bus.publish(activity_feed.EV_CONVERSATION_ACTIVITY, x=1)
        assert len(received) == 1
        handle()
        activity_feed.activity_bus.publish(activity_feed.EV_CONVERSATION_ACTIVITY, x=2)
        assert len(received) == 1, "退订后不再收到活动事件"
    finally:
        handle()
        reg.clear()


def test_view_pending_state_and_projection_reuse_contract():
    ui_dir = Path(__file__).resolve().parents[2] / "plugins" / "history-manager" / "ui"
    js = (ui_dir / "view.js").read_text(encoding="utf-8")
    assert "flushPendingState();" in js
    assert "pendingState.unreadRows[id]" in js
    assert "const prevByKey = new Map();" in js
    assert "sameTreeItem(prev, item) ? prev : item" in js


def test_select_refresh_only_sends_selected_id_and_keeps_structure(monkeypatch):
    web = _web()
    records = _records() + [{"session_id": "s2", "title": "C"}]
    current = {"session_id": "s0", "window_id": "w0"}
    page = _make_page(web)
    page.context = {}
    page._snapshot = lambda: current
    page._project_names = lambda: []
    page._data = lambda: web.HistoryPage._data(page)
    page.refresh = lambda: web.HistoryPage.refresh(page)
    calls = []
    page._relative_time = lambda t: calls.append(t) or t
    monkeypatch.setattr(web.time, "time", lambda: 60)
    monkeypatch.setattr(web, "_api", _api_for(records))
    page.refresh()
    version = page.emitted[0][1]["rev"]
    untouched = page._rows_cache[0][2]
    calls.clear()
    current.update(session_id="s1", window_id="w1")
    page.refresh()
    page.refresh()
    assert not calls
    assert page._rows_cache[0][2] is untouched
    assert [event for event, _ in page.emitted] == ["data", "delta"]
    delta = page.emitted[-1][1]
    assert delta["id"] == "s1" and delta["windowId"] == "w1" and delta["rev"] > version
    assert "rows" not in delta
    records[0] = dict(records[0], title="新标题", preview="新摘要")
    page.refresh()
    assert page.emitted[-1][0] == "delta"
    assert page.emitted[-1][1]["edits"]["s0"]["title"] == "新标题"
    assert page.emitted[-1][1]["edits"]["s0"]["desc"] == "新摘要"
    records.reverse()
    page.refresh()
    assert page.emitted[-1][0] == "data"
    assert page.emitted[-1][1]["rows"][-1]["title"] == "新标题"


def test_state_change_does_not_visit_unrelated_sessions(monkeypatch):
    web = _web()
    records = _records() + [dict(session_id="s2", team_run_id="t", members=[{"session_id": "m"}])]
    page = _make_page(web)
    monkeypatch.setattr(web, "_api", _api_for(records))
    rows = page._history_rows()
    web._mark_pushed_state(page)

    class Unrelated(dict):
        def __getitem__(self, key):
            pytest.fail(f"后台成员的状态变化不应读取无关会话 {key}")

    rows[0] = Unrelated(rows[0])
    page._runtime_states = lambda: {"m": "streaming"}
    page._emit_state_refresh()
    assert rows[-1]["state"] == "streaming"
    assert page.emitted[-1][1]["members"] == {"m": "streaming"}
    page._runtime_states = lambda: {}
    page._emit_state_refresh()
    assert rows[-1]["unread"] and rows[-1]["members"][0]["unread"]
    assert page.emitted[-1][1]["unreadRows"] == {"t:默认项目": True}


def test_bridge_keeps_text_edits_across_rapid_selection():
    bridge_type = import_module("plugins.history-manager.ui.webui.bridge").WebUIBridge
    bridge = SimpleNamespace(_ready=False, _queue={})
    bridge_type.emit(bridge, "delta", {"rev": 4, "id": "a", "edits": {"a": {"title": "标题"}}})
    bridge_type.emit(bridge, "delta", {"rev": 5, "id": "b", "edits": {"b": {"title": "新标题"}}})
    bridge_type.emit(bridge, "delta", {"rev": 6, "id": "c", "edits": {"a": {"meta": "刚刚"}}})
    assert bridge._queue["delta"] == {
        "rev": 6,
        "id": "c",
        "edits": {"a": {"title": "标题", "meta": "刚刚"}, "b": {"title": "新标题"}},
    }
    bridge_type.emit(bridge, "data", {"rev": 7, "rows": []})
    assert "delta" not in bridge._queue


def test_select_with_stale_document_gets_full_snapshot(monkeypatch):
    web = _web()
    records = _records()
    page = _make_page(web)
    page.context = {}
    page._project_names = lambda: []
    page._data = lambda: web.HistoryPage._data(page)
    page._select = lambda *_: {"ok": True}
    monkeypatch.setattr(web, "_api", _api_for(records))
    version = web.HistoryPage.rpc_data(page)["rev"]
    records.reverse()
    web.HistoryPage.refresh(page)
    current = web.HistoryPage.rpc_select(page, "s0", rev=version)
    assert [r["id"] for r in current["data"]["rows"]] == ["s1", "s0"]
    assert current["data"]["rev"] > version


def test_archived_rows_preserve_header_and_legacy_fields(monkeypatch):
    web = _web()
    page = _make_page(web)
    calls = []
    page._archive_meta = lambda path: calls.append(path) or {"title": "旧标题", "preview": "旧预览"}
    records = [
        {"path": "a.jsonl.zst", "title": "压缩归档", "project": "项目一"},
        {"path": "b.json", "title": "备用标题"},
    ]
    monkeypatch.setattr(web, "_api", lambda cap: {"archived": records.copy})
    rows = web.HistoryPage._archived_rows(page)
    assert calls == ["b.json"]
    assert [(row["title"], row["desc"], row["project"]) for row in rows] == [
        ("压缩归档", "", "项目一"),
        ("旧标题", "旧预览", ""),
    ]
