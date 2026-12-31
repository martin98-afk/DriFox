"""侧栏结构补丁、紧凑快照和真实 Servo 文档的顺序一致性。"""

import json
from importlib import import_module
from types import SimpleNamespace

import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.plugins.test_history_web_incremental import _api_for, _make_page, _records, _web
from tests.plugins.test_history_web_switcher import _reader


def _fixture(monkeypatch, records):
    web = _web()
    monkeypatch.setattr(web, "_api", _api_for(records))
    page = _make_page(web)
    page.context = {"embedded": True}
    page._project_names = lambda: []
    page._data = lambda: web.HistoryPage._data(page)
    page.refresh = lambda: web.HistoryPage.refresh(page)
    page.refresh()
    return page


def test_fronts_match_snapshot_and_drop_obsolete_edits(monkeypatch):
    records = _records()
    records.insert(
        1,
        {
            "session_id": "lead",
            "team_run_id": "team",
            "project": "项目 P",
            "members": [{"session_id": "mate", "agent_name": "成员"}],
        },
    )
    page = _fixture(monkeypatch, records)
    first = page.emitted[0][1]
    records[-1] = dict(records[-1], title="旧改名")
    page._history_rows()
    records.insert(0, dict(records.pop(), title="最终标题", last_user_ts="2026-12-21 08:00:00"))
    page._snapshot = lambda: {"session_id": "mate"}
    page.refresh()
    event, delta = page.emitted[-1]
    assert event == "delta" and delta["base"] == first["rev"]
    assert delta["id"] == "team:项目 P"
    assert not delta.get("edits")
    assert delta["fronts"] == [{"remove": 2, "drop": "s1", "row": page._rows_cache[0][0]}]
    assert page._rows_cache[0][0]["title"] == "最终标题"
    assert [row["id"] for row in first["rows"]] == ["s0", "team:项目 P", "s1"]
    assert first["rows"][0]["selected"] and first["rows"][-1]["title"] == "会话 B"
    assert page._row_index == {"s1": 0, "s0": 1, "lead": 2, "mate": 2}
    assert page._known_ids == set(page._row_index)
    # 复杂重排、团队拆除、项目变化必须完整重建。
    records.reverse()
    page.refresh()
    assert page.emitted[-1][0] == "data"
    records.pop(0)
    page.refresh()
    assert page.emitted[-1][0] == "data" and "mate" not in page._known_ids
    records.insert(0, dict(records[0], session_id="new", project="新项目", last_user_ts="2026-12-29 08:00:00"))
    page.refresh()
    assert page.emitted[-1][0] == "data" and "新项目" in page.emitted[-1][1]["projects"]


@pytest.mark.parametrize("move", [False, True])
def test_outdated_click_does_not_consume_edits_needed_by_later_click(monkeypatch, move):
    """有两个选择请求在途时，先回到前端的那个也要能单独恢复完整列表。"""
    web = _web()
    records = _records()
    page = _fixture(monkeypatch, records)
    first = page.emitted[-1][1]["rev"]
    records[0] = dict(records[0], title="第一轮改名")
    page.refresh()
    second = page.emitted[-1][1]["rev"]
    if move:
        records.insert(0, dict(records.pop(), last_user_ts="2026-12-21 08:00:00"))
    else:
        records[1] = dict(records[1], title="第二轮改名")
    # 第一次点击基于旧快照，由完整响应带上新的前插或改名。此时响应还未到达页面。
    page._select = lambda *_: {"ok": True}
    earlier = web.HistoryPage.rpc_select(page, "s0", rev=first)
    assert earlier["data"]["rev"] > second
    # 后一个响应可能先到，不能只给选中补丁，否则旧响应会因版本较低被丢弃。
    page._snapshot = lambda: {"session_id": "s1"}
    later = web.HistoryPage.rpc_select(page, "s1", rev=second)
    assert later["data"]["rev"] > earlier["data"]["rev"]
    assert later["data"]["rows"] == page._rows_cache[0]
    assert [row["id"] for row in later["data"]["rows"] if row["selected"]] == ["s1"]


def test_insertion_eviction_and_read_tracking(monkeypatch):
    records = _records()
    page = _fixture(monkeypatch, records)
    page._unread.add("s1")
    records.insert(0, dict(records[0], session_id="s2"))
    page.refresh()
    front = page.emitted[-1][1]["fronts"][0]
    assert front["drop"] == "" and front["remove"] == 2
    assert page._known_ids == {"s0", "s1", "s2"}
    records.pop()
    records.insert(0, dict(records[0], session_id="s3"))
    page.refresh()
    assert page.emitted[-1][1]["fronts"][0]["drop"] == "s1"
    assert page._known_ids == {"s0", "s2", "s3"} and not page._unread
    page._result = _web().HistoryPage._result
    assert _web().HistoryPage.rpc_mark_read(page, ["s1", "s3"], read=False)["ok"]
    assert page._unread == {"s3"} and page._rows_cache[0][0]["unread"]


def test_ended_ids_kept_only_while_window_still_stale(monkeypatch):
    web = _web()
    ended = {f"s{i}" for i in range(5000)}
    api: dict = {"sessions": lambda: 1 / 0}
    monkeypatch.setattr(web, "_api", lambda cap: api)
    assert web.HistoryPage._runtime_states(ended) == {}
    assert len(ended) == 5000
    api["sessions"] = lambda: [{"session_id": "s1", "state": "streaming"}, {"session_id": "s2", "state": "idle"}]
    assert web.HistoryPage._runtime_states(ended) == {}
    assert ended == {"s1"}
    api["states"] = lambda: {"s1": "thinking"}
    assert web.HistoryPage._runtime_states(ended) == {"s1": "thinking"}
    api["sessions"] = list
    web.HistoryPage._runtime_states(ended)
    assert not ended


def test_compact_rpc_preserves_fields_and_unknown_types(monkeypatch):
    from datetime import datetime

    bridge = import_module("plugins.history-manager.ui.webui.bridge").WebUIBridge
    row = _fixture(monkeypatch, _records())._rows_cache[0][1]
    # 每次删一个字段，再用扩展字段补齐原长度，不能误入紧凑路径。
    custom = [dict({k: v for k, v in row.items() if k != key}, custom=key) for key in row]
    data = {"tab": "history", "rows": [row] * 200 + custom}
    stub = SimpleNamespace(_page=SimpleNamespace(rpc=lambda method, _: {"data": data} if method == "select" else data))
    for key in ("data", "filter_project", "switch_tab", "select"):
        reply = json.loads(bridge.call(stub, key, "{}"))
        assert reply["ok"]
        value = reply["value"]["data"] if key == "select" else reply["value"]
        assert value["packed"] and value["rows"][0][0] == "s1"
        assert value["rows"][200:] == custom
    # 原有的 default=str 扩展类型和超大整数仍按兼容路径发送。
    data["rows"].append(dict(row, stamp=datetime(2026, 12, 12, 12), number=2**90))
    assert json.loads(bridge.call(stub, "data", "{}"))["value"]["rows"][-1] == {
        **row,
        "stamp": "2026-12-12 12:00:00",
        "number": 2**90,
    }
    data["tab"] = "archived"
    assert "packed" not in json.loads(bridge.call(stub, "switch_tab", "{}"))["value"]


def test_bridge_bounds_suspended_queue_and_preserves_extension_fields(monkeypatch):
    bridge = import_module("plugins.history-manager.ui.webui.bridge")
    stub = SimpleNamespace(_ready=False, _queue={})
    row = _fixture(monkeypatch, _records())._rows_cache[0][1]
    extra = {**row, "extension": "自定义"}
    del extra["branch"]
    data = {"tab": "history", "rows": [row] * 200 + [extra]}
    packed = bridge._event_payload("data", data)
    assert packed["packed"] and len(packed["rows"][0]) == 5
    assert packed["rows"][-1] is extra and data["rows"][0] is row
    assert bridge._event_payload("data", packed) is packed
    for other in (None, data["rows"] + [["extension"]]):
        foreign = dict(data, rows=other)
        assert bridge._event_payload("data", foreign) is foreign
    unusual = [dict(row, members=None), dict(row, state=None), dict(row, pinned=0)]
    assert bridge._event_payload("data", dict(data, rows=data["rows"] + unusual))["rows"][-3:] == unusual
    for rev in range(1, 200):
        patch = {"rev": rev, "base": rev - 1, "fronts": [{"drop": "", "row": row, "remove": rev}]}
        bridge.WebUIBridge.emit(stub, "delta", patch)
    assert stub._queue["delta"] == {"reload": True, "rev": 199}
    bridge.WebUIBridge.emit(stub, "data", data)
    assert stub._queue == {"data": data}


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_servo_mixed_snapshot_and_coalesced_updates(qtbot, monkeypatch):
    web = _web()
    records: list[dict] = [dict(_records()[0], session_id=f"s{i}", title=f"原题 {i}") for i in range(305)]
    records[7]["title"] = '换行\n引号"\\ \u2028\u2029 🦊'
    records[15]["pinned"] = True
    records[29].update(team_run_id="t", members=[{"session_id": "agent", "agent_name": "成员"}])
    current = {"session_id": "s0"}
    active = {"s8": "thinking"}
    monkeypatch.setattr(web, "_api", _api_for(records))
    monkeypatch.setattr(web.HistoryPage, "_snapshot", staticmethod(lambda: current))
    monkeypatch.setattr(web.HistoryPage, "_runtime_states", staticmethod(lambda: dict(active)))
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(lambda: {"layout": "merged"}))
    page = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(page)
    page.resize(300, 540)
    page.show()
    js = _reader(page, qtbot)
    qtbot.waitUntil(lambda: page._ready and js("state.rows.length === 305"), timeout=10000)

    def verify():
        assert json.loads(js("JSON.stringify(state.rows)")) == page._rows_cache[0]
        assert js("stateRowById.size") == len(records)
        assert js("state.rows.every(row => stateRowById.get(row.id) === row)")
        assert js("stateMemberById.size === 1 && memberOwners.size === 1")
        assert js("memberOwners.get('agent').members[0] === stateMemberById.get('agent')")
        assert js("state.rev") == page._ui_rev
        assert js("selectedRow?.id") == page._selected_row

    verify()
    js("window.savedRows = stateRowById; window.savedMembers = stateMemberById; true")
    records[10] = dict(records[10], title="需要覆盖")
    records[11] = dict(records[11], title="保留改名")
    page.refresh()
    records.insert(0, dict(records.pop(10), title="续聊后", last_user_ts="2026-12-21 08:00:00"))
    current["session_id"] = "agent"
    active.clear()
    active["s10"] = "streaming"
    page.refresh()
    records.pop()
    records.insert(0, dict(records[0], session_id="new", title="新会话"))
    page.refresh()
    records[1] = dict(records[1], preview="更新的摘要")
    page.refresh()
    assert len(page._bridge._queue["delta"]["fronts"]) == 2
    page._bridge._flush_events()
    qtbot.waitUntil(lambda: js("state.rev") == page._ui_rev)
    verify()
    assert js("state.rows[1].title") == "续聊后"
    assert js("stateRowById.get('s8').unread") is True
    assert js("!stateRowById.has('s304')")
    # 同一拍里来回移动选中行。前插期间应保留团队索引及其活动状态。
    for position in (1, 5, 1):
        moved = records.pop(position)
        records.insert(0, dict(moved, last_user_ts="2026-12-21 09:00:00"))
        current["session_id"] = moved["session_id"]
        active["agent"] = "streaming"
        page.refresh()
    assert len(page._bridge._queue["delta"]["fronts"]) == 3
    page._bridge._flush_events()
    qtbot.waitUntil(lambda: js("state.rev") == page._ui_rev)
    verify()
    assert js("stateMemberById.get('agent').state") == "streaming"
    assert js("window.savedRows === stateRowById && window.savedMembers === stateMemberById")
    # 移除位置不符应丢弃整个补丁，通过 RPC 重新取得权威快照。
    records.insert(0, dict(records.pop(54), last_user_ts="2026-12-22 08:00:00"))
    page.refresh()
    page._bridge._queue["delta"]["fronts"][0]["drop"] = "wrong"
    page._bridge._flush_events()
    qtbot.waitUntil(lambda: js("state.rev") == page._ui_rev)
    verify()
    # 筛选项目和从归档返回也会直接获得整表，实际经过桥接层再检查完整模型。
    js("filterProject('项目 P'); true")
    qtbot.waitUntil(lambda: js("state.filter === '项目 P'"))
    verify()
    monkeypatch.setattr(web.HistoryPage, "_archived_rows", lambda self: [])
    js("switchTab('archived'); true")
    qtbot.waitUntil(lambda: js("state.tab === 'archived' && state.rows.length === 0"))
    js("switchTab('history'); true")
    qtbot.waitUntil(lambda: js("state.tab === 'history' && state.rows.length === 305"))
    verify()
