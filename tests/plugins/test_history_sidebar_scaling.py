"""历史侧栏的后台会话去重、选中态与项目可见性。"""

import gc
import weakref
from importlib import import_module

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.plugins.test_history_web_incremental import _api_for, _make_page, _web
from tests.plugins.test_history_web_switcher import _reader


@pytest.mark.parametrize("kind", ["team", "temp"])
def test_running_placeholder_replaced_when_session_joins_another_row(monkeypatch, kind):
    web = _web()
    records, temp = [{"session_id": "old"}], []
    api = {
        "session.list": lambda **kwargs: [{"session_id": "bg", "thread": True, "title": "首问"}],
        "session.history": {"list": lambda *args: records, "temp_sessions": lambda: temp},
    }
    monkeypatch.setattr(web, "_api", api.get)
    page = _make_page(web)
    page._snapshot = lambda: {"session_id": "", "window_id": "w0"}
    page._runtime_states = lambda: {"bg": "streaming"}
    before = page._history_rows()
    assert [row["id"] for row in before] == ["bg", "old"]
    assert page._history_rows() is before
    records.clear()
    if kind == "team":
        records.append({"team_run_id": "run", "project": "P", "members": [{"session_id": "bg"}]})
    else:
        temp.append({"session_id": "bg", "title": "临时会话"})
    rows = page._history_rows()
    assert [row["id"] for row in rows] == ["run:P" if kind == "team" else "bg"]
    assert rows[0]["state"] == "streaming" and not rows[0]["selected"]
    assert not page._thread_rows
    page._snapshot = lambda: {"session_id": "bg", "window_id": "w0"}
    assert page._history_rows()[0]["selected"]


def test_empty_selection_does_not_match_team_without_session_id(monkeypatch):
    web = _web()
    monkeypatch.setattr(web, "_api", _api_for([{"team_run_id": "team", "members": [{"session_id": "m"}]}]))
    page = _make_page(web, current_id="")
    assert not page._history_rows()[0]["selected"]
    assert not page._selected_row


@pytest.mark.parametrize("member", [True, False])
def test_rejected_selection_preserves_unread_and_manual_marker(monkeypatch, member):
    web = _web()
    page = _make_page(web)
    page._result = web.HistoryPage._result
    page._manual_unread_current = "s0"
    page._unread = {"s0", "s1"}
    if member:
        page._member_lookup["s1"] = {"session_id": "s1"}
    calls = []

    def reject(target, message_id):
        calls.append((target, message_id))
        return False

    api = {"team.session": {"enter_member": reject}, "session.manage": {"request_select": reject}}
    monkeypatch.setattr(web, "_api", api.get)
    assert web.HistoryPage.rpc_select(page, "s1", "last") == {"ok": False}
    assert calls == [(page._member_lookup.get("s1", "s1"), "last")]
    assert page._unread == {"s0", "s1"}
    assert page._manual_unread_current == "s0"


def test_empty_history_forgets_unread_like_any_other_eviction(monkeypatch):
    web = _web()
    records = [{"session_id": "s1"}]
    monkeypatch.setattr(web, "_api", _api_for(records))
    page = _make_page(web)
    page._unread = {"s1"}
    assert page._history_rows()[0]["unread"]
    records.clear()
    assert page._history_rows() == []
    assert not page._unread


def test_silent_unread_changes_are_reconciled_against_last_delivery(monkeypatch):
    web = _web()
    records = [{"session_id": f"s{i}"} for i in range(3)]
    monkeypatch.setattr(web, "_api", _api_for(records))
    page = _make_page(web)
    page._history_rows()
    web._mark_pushed_state(page)
    page._unread.add("s1")
    page._history_rows()
    page._unread = {"s2"}
    page._emit_state_refresh()
    assert page.emitted == [("state", {"rows": {}, "members": {}, "unreadRows": {"s2": True}})]
    assert [row["unread"] for row in page._rows_cache[0]] == [False, False, True]
    page._emit_state_refresh()
    assert len(page.emitted) == 1
    baseline = page._cached_unread
    page._runtime_states = lambda: {"s2": "thinking"}
    page._emit_state_refresh()
    assert page._pushed_unread is page._cached_unread is baseline


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_fold_and_pin_indexes_follow_preference_changes_and_selected_session(qtbot, monkeypatch):
    web = _web()
    records = [{"session_id": f"s{i}", "project": f"P{i // 6}"} for i in range(600)]
    monkeypatch.setattr(web, "_api", _api_for(records))
    monkeypatch.setattr(web.HistoryPage, "_snapshot", staticmethod(lambda: {"session_id": "s599"}))
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(dict))
    page = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(page)
    page.resize(300, 540)
    page.show()
    js = _reader(page, qtbot)
    qtbot.waitUntil(lambda: page._ready and js("state.rows.length === 600"), timeout=10000)
    assert js("""(() => {
        prefs.folded = state.projects.slice();
        prefs.hidden = state.projects.filter(p => p !== 'P99');
        prefs.pinned = ['P99'];
        draw();
        const headers = () => list.items.filter(it => it.kind === 'project');
        const pinned = headers().map(it => [it.id, it.folded, it.pinned, it.sectionId]);
        prefs.folded = prefs.pinned = [];
        draw();
        const selected = list.items.filter(it => it.selected).map(it => [it.id, it.sectionId]);
        state.filter = 'P5';
        draw();
        return [pinned, selected, headers().map(it => [it.id, it.folded, it.pinned, it.sectionId])];
    })()""") == [
        [["P99", True, True, "pins"]],
        [["s599", "recent"], ["s599", "projects"]],
        [["P5", False, False, "projects"]],
    ]
    # 菜单使用同一份可见范围。显式选中的隐藏项目可单独标已读，全局操作跳过它。
    assert js("""(() => {
        const savedMenu = menu, savedAct = act;
        const offered = [], targets = [];
        try {
            menu = (_, items) => offered.push(items.find(item => item.icon === 'collapse').label);
            act = (_, args) => targets.push(args.session_ids);
            state.rows.forEach(row => row.unread = true);
            markReadItems()[0].action();
            state.filter = state.filterAll;
            markReadItems()[0].action();
            settingsMenu();
            prefs.folded = state.projects.slice();
            settingsMenu();
            return [offered, targets];
        } finally { menu = savedMenu; act = savedAct; }
    })()""") == [
        ["折叠所有项目", "展开所有项目"],
        [[f"s{i}" for i in range(30, 36)], [f"s{i}" for i in range(594, 600)]],
    ]


def test_destroyed_history_page_releases_listeners_and_cached_rows(qtbot, monkeypatch):
    web = _web()
    service = import_module("plugins.history-manager.ui").HistoryService()
    live = QWidget()
    qtbot.addWidget(live)
    service.bind_page(live)
    listeners = []

    def subscribe(callback):
        listeners.append(callback)
        return lambda: listeners.remove(callback)

    api = {
        "conversation.activity": {"subscribe": subscribe, "subscribe_states": subscribe},
        "session.history": {"list": lambda *args: [{"session_id": "s1"}]},
    }
    monkeypatch.setattr(web, "_api", api.get)
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(dict))
    monkeypatch.setattr(web.HistoryPage, "_create_view", lambda self: None)
    page = web.HistoryPage()
    service.bind_page(page)
    page._subscribe_activity()
    page._subscribe_activity()
    assert len(listeners) == 2 and service.page is page
    assert page._history_rows()[0]["id"] == "s1"
    ref = weakref.ref(page)
    page.deleteLater()
    QCoreApplication.sendPostedEvents(page, QEvent.DeferredDelete)
    assert not listeners
    del page
    gc.collect()
    # 即使尚未调用 service.pages() 对账，也必须释放旧页及整份历史缓存。
    assert ref() is None
    assert service.page is live and service.pages() == [live]
