# -*- coding: utf-8 -*-
"""归档列表恢复/删除后列表不刷新的回归测试。

模拟 view.js 的 apply() 防旧闸门（data.rev <= state.rev 直接跳过）与
act('restore') 的回拉顺序（restore RPC 内部先触发宿主 refresh 推送，再 rpc_data）。
"""
from __future__ import annotations

from importlib import import_module
from types import SimpleNamespace


def _web():
    return import_module("plugins.history-manager.ui.history_web_page")


def _make_archive_env(web, monkeypatch):
    archived = [
        {"path": "/tmp/a1.json", "session_id": "a1", "title": "归档一"},
        {"path": "/tmp/a2.json", "session_id": "a2", "title": "归档二"},
    ]
    history = [
        {
            "session_id": "s1",
            "title": "历史一",
            "project": "默认项目",
            "last_time": "2026-12-27 10:00:00",
            "preview": "",
            "pinned": False,
        }
    ]

    def _write_for(cap):
        if cap == "session.history":
            return {
                "archived": lambda: [dict(r) for r in archived],
                "list": lambda *a, **k: [dict(r) for r in history],
                "projects": lambda: sorted({r["project"] for r in history}),
                "temp_sessions": lambda: [],
                "pinned_draft": lambda: "",
                "section_draft": lambda: {},
            }
        if cap == "session.history.write":
            def restore(path, *, notify=True):
                assert not notify, "页面自行反馈，不能再弹出宿主底栏"
                hit = next((r for r in archived if r["path"] == path), None)
                if hit is None:
                    return False
                archived.remove(hit)
                history.insert(
                    0,
                    {
                        "session_id": hit["session_id"],
                        "title": hit["title"],
                        "project": "默认项目",
                        "last_time": "2026-12-27 12:00:00",
                        "preview": "",
                        "pinned": False,
                    },
                )
                return True

            def delete_archived(path):
                hit = next((r for r in archived if r["path"] == path), None)
                if hit is None:
                    return False
                archived.remove(hit)
                return True

            return {"restore": restore, "delete_archived": delete_archived}
        return None

    monkeypatch.setattr(web, "_api", _write_for)

    page = SimpleNamespace(
        _tab="archived",
        _filter=web._FILTER_ALL,
        _preferences={},
        _member_lookup={},
        _last_states={},
        _last_emitted_rev=None,
        _ui_rev=0,
        _rows_version=0,
        _rows_cache=None,
        _rows_cache_key=None,
        _rows_cache_records=None,
        _context={"embedded": True},
        context={"embedded": True},
        _row_index={},
        _preview_dirs={},
        _known_ids=set(),
        _selected_row="",
        _time_bucket=0,
        emitted=[],
    )
    page._data = lambda: web.HistoryPage._data(page)
    page._snapshot = lambda: {"session_id": "s1", "window_id": "w1"}
    page._runtime_states = lambda: {}
    page._relative_time = web.HistoryPage._relative_time
    page._branch = web.HistoryPage._branch
    page._dominant_state = web.HistoryPage._dominant_state
    page._history_rows = lambda: web.HistoryPage._history_rows(page)
    page._archived_rows = lambda: web.HistoryPage._archived_rows(page)
    page._archive_meta = lambda path: {}
    page._project_names = lambda: ["默认项目"]
    page._sync_section_draft = lambda value, rows: {}
    page._row_projects = {"默认项目"}
    page._result = lambda ok: {"ok": bool(ok)}
    page.refresh = lambda: web.HistoryPage.refresh(page)
    page.emit = lambda event, payload=None: page.emitted.append((event, payload))
    return page


def _apply(state, data):
    """与 view.js apply(data) 同口径的版本闸门。"""
    if data and data.get("rev") is not None and state.get("rev") is not None and data["rev"] <= state["rev"] and state.get("rows"):
        return
    state.update(data)


def test_restore_in_archived_tab_refreshes_list_and_history(monkeypatch):
    web = _web()
    page = _make_archive_env(web, monkeypatch)

    web.HistoryPage.rpc_data(page)
    initial = web.HistoryPage.rpc_data(page)
    state = {}
    _apply(state, initial)
    assert [r["id"] for r in state["rows"]] == ["/tmp/a1.json", "/tmp/a2.json"]

    restore_api = page  # rpc_restore 走 _api("session.history.write")
    result = web.HistoryPage.rpc_restore(restore_api, path="/tmp/a1.json")
    assert result["ok"] is True

    # Python 侧 rpc_restore / _notify_history_data_changed 应主动把新快照推出来
    pushed = [payload for event, payload in page.emitted if event == "data"]
    assert pushed, "rpc_restore 成功后未向页面推送 data 事件"
    assert pushed[-1]["rev"] > state["rev"], "归档页行变化时 rev 未递增"
    for payload in pushed:
        _apply(state, payload)
    # JS act('restore') 随后 rpc('data') 再 apply（大概率已被 bridge.discard('data') 去重）
    _apply(state, web.HistoryPage.rpc_data(page))

    assert [r["id"] for r in state["rows"]] == ["/tmp/a2.json"], (
        "恢复归档后归档列表未去掉已恢复项（rev 未递增导致前端拒绝新快照）"
    )

    # 切回历史 tab 也应能看到恢复的会话
    switched = web.HistoryPage.rpc_switch_tab(page, tab="history")
    assert "a1" in [r["session_id"] for r in switched["rows"]]


def test_delete_in_archived_tab_refreshes_list(monkeypatch):
    web = _web()
    page = _make_archive_env(web, monkeypatch)

    initial = web.HistoryPage.rpc_data(page)
    state = {}
    _apply(state, initial)

    # 删除不再真实弹窗（_make_archive_env 直接模拟底层 delete_archived），
    # 但宿主 refresh 通知在真实 _on_archived_session_deleted 中同样会触发。
    result = web.HistoryPage.rpc_delete_archived(page, path="/tmp/a1.json")
    assert result["ok"] is True
    page.refresh()
    for event, payload in page.emitted:
        if event == "data":
            _apply(state, payload)
    _apply(state, web.HistoryPage.rpc_data(page))

    assert [r["id"] for r in state["rows"]] == ["/tmp/a2.json"]


def test_failed_restore_returns_false_without_success_refresh(monkeypatch):
    web = _web()
    page = _make_archive_env(web, monkeypatch)
    assert not web.HistoryPage.rpc_restore(page, path="/tmp/no-such-session.json")["ok"]
    assert not page.emitted
