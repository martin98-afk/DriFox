"""侧栏会话行删除、热更新交接和项目树排序回归。"""

from types import SimpleNamespace

import pytest

from plugins.qt_frontend.widgets.tab_panel import TabItem, TabPanel


@pytest.fixture
def panel(qtbot):
    result = TabPanel(defer_content=True)
    qtbot.addWidget(result)
    result._history_host.show()
    return result


def test_activity_row_teams_follow_interleaved_removals_and_handoff(panel, qtbot):
    panel.begin_batch_add()
    for i, team in enumerate(["", "a", "", "a", "b", "b", ""]):
        panel.add_tab(str(i), team_id=team, session_id=str(i))
    panel.end_batch_add()
    panel.set_active_index(5)
    panel.update_tab_question(5, True)
    panel.begin_batch_remove()
    for index in (4, 2, 1):
        panel.remove_tab(index)
    panel.end_batch_remove()
    assert panel._item_sids == ["0", "3", "5", "6"]
    assert panel.active_index == 2 and panel._item_team == {0: "", 1: "a", 2: "b", 3: ""}
    other = TabPanel(defer_content=True)
    qtbot.addWidget(other)
    other._item_team = dict(panel._item_team)
    other._items = list(panel._items)
    other._item_sids = list(panel._item_sids)
    other._rebuild_team_layout()
    assert other._team_groups["b"]._team_question_count == 1
    other.remove_tab(1)
    assert other._item_team[1] == "b" and panel._item_team[1] == "a"


def test_project_tree_interleaves_pinned_history_and_open_tabs_by_time(panel, monkeypatch):
    def record(sid, when):
        return {"session_id": sid, "project": "demo", "last_time": when, "pinned": True}

    rows = [record("old", "2026-01-01"), record("new", "2026-03-01"), record("open", "2026-02-01")]
    history = SimpleNamespace(get_history_list=lambda **kw: rows, get_projects=lambda: ["demo"])
    current = SimpleNamespace(backend=SimpleNamespace(history_manager=history), _current_project="demo")
    host = SimpleNamespace(_windows=[current], get_current_window=lambda: current)
    monkeypatch.setattr(panel, "_resolve_tab_host", lambda: host)
    panel.add_tab("活动", session_id="open")
    specs = panel._collect_tree_specs()
    assert [s.key for s in specs] == ["project:demo", "session:new", "tab:open", "session:old"]
    assert specs[0].active_count == 1 and specs[0].subtitle == "3 个会话"


def test_activity_listener_disposes_with_qt_owner(qapp, monkeypatch):
    from PyQt5 import sip
    from PyQt5.QtCore import pyqtSignal
    from PyQt5.QtWidgets import QWidget

    from plugins.qt_frontend import dependencies
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    class Window(QWidget):
        activity_changed = pyqtSignal(str, object)
        _init_activity_strip = TabManagerWindow._init_activity_strip
        _on_service_activity_changed = TabManagerWindow._on_service_activity_changed
        _on_activity_strip_activated = TabManagerWindow._on_activity_strip_activated
        _on_activity_changed_ui = TabManagerWindow._on_activity_changed_ui
        _on_service_sweep = TabManagerWindow._on_service_sweep

    listeners = []
    service = SimpleNamespace(
        add_activity_listener=listeners.append,
        remove_activity_listener=listeners.remove,
        list_active=list,
    )
    monkeypatch.setattr(dependencies, "session_activity", service)
    win = Window()
    win._tab_panel = TabPanel(win, defer_content=True)
    win._init_activity_strip()
    win._init_activity_strip()
    assert len(listeners) == 1
    sip.delete(win)
    assert not listeners


def test_close_finished_background_activity_removes_only_unread_row(panel, monkeypatch):
    from plugins.qt_frontend import dependencies
    from plugins.qt_frontend.widgets.activity_strip import ActivityStrip
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow
    from plugins.session_events.activity import ActivityRow, ActivityState

    strip = ActivityStrip(panel)
    strip.set_active_session("current")
    for sid in ("current", "done"):
        strip.apply(sid, ActivityRow(sid, ActivityState.RUNNING))
    strip.apply("done", None)
    assert strip.is_unread("done") and panel._unread_count == 1
    monkeypatch.setattr(dependencies, "session_activity", SimpleNamespace(activity=lambda sid: None))

    class Host(SimpleNamespace):
        _on_tab_close_requested = TabManagerWindow._on_tab_close_requested

    host = Host(_activity_strip=strip, _single_view=lambda: None)
    host._on_tab_close_requested(1)
    assert strip.session_ids() == ["current"] and not strip.is_unread("done")
    assert panel._unread_count == 0 and panel._streaming_count == 1


@pytest.mark.parametrize("destroy_page", [True, False])
def test_closed_team_page_drops_parked_state_and_only_its_own_scope(qtbot, monkeypatch, destroy_page):
    from PyQt5.QtWidgets import QStackedWidget, QWidget

    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow
    from plugins.qt_frontend.widgets.workspace_page_host import WorkspacePageHost

    area = QStackedWidget()
    qtbot.addWidget(area)
    pages = WorkspacePageHost()

    class Host(SimpleNamespace):
        _drop_session_workspace_state = TabManagerWindow._drop_session_workspace_state

    host = Host(_content_area=area, _workspace_page_host=pages)
    pages._tab_window = host
    registry = SimpleNamespace(take_docked_widget=lambda widget: False, drop_scope_state=lambda sid: None)
    monkeypatch.setattr(UIPluginRegistry, "get_instance", lambda: registry)
    for name in ("left", "right"):
        widget = QWidget()
        area.addWidget(widget)
        pages._parked[name, name, "run"] = (None, widget, {"window_id": name})
        pages._team_views[name] = (name, "run", {"query": name})
    if destroy_page:
        assert pages.destroy_page("left")
    else:
        host._drop_session_workspace_state("left")
    assert list(pages._team_views) == ["right"]
    assert list(pages._parked) == [("right", "right", "run")]
    assert area.count() == 1 and area.currentWidget() is pages._parked["right", "right", "run"][1]


def test_animation_targets_follow_status_and_team_changes(qtbot):
    panel = TabPanel(defer_content=True)
    qtbot.addWidget(panel)
    panel.set_mode("list", persist=False)
    panel.set_collapsed(True)
    panel.resize(72, 740)
    panel.begin_batch_add()
    for i in range(20):
        panel.add_tab(str(i))
    panel.end_batch_add()
    panel.show()
    row = panel._items[0]
    assert isinstance(row, TabItem)
    icon = row._icon_widget
    qtbot.waitUntil(lambda: not icon.visibleRegion().isEmpty())

    panel.update_tab_unread(0, True)
    assert row._status_caption == "未读" and not panel._animated_icons
    assert panel._anim_timer is None or not panel._anim_timer.isActive()
    panel.update_tab_unread(0, False)
    assert not panel._animated_icons
    panel.update_tab_streaming(0, True)
    assert panel._animated_icons == {icon}
    panel._anim_clock.invalidate()
    panel._on_anim_tick()
    assert icon._ring_phase == panel._anim_phase > 0
    panel.set_tab_team(0, "group")
    team = panel._team_groups["group"]._team_icon
    assert panel._animated_icons == {team}
    panel.set_tab_team(0, "")
    restored = panel._items[0]
    assert isinstance(restored, TabItem)
    assert panel._animated_icons == {restored._icon_widget}
    panel.remove_tab(0)
    assert not panel._animated_icons


def test_team_release_without_window_deletes_loaded_and_parked_pages(qapp, monkeypatch):
    from PyQt5 import sip
    from PyQt5.QtCore import QCoreApplication, QEvent
    from PyQt5.QtWidgets import QWidget

    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.widgets.workspace_page_host import WorkspacePageHost

    registry = SimpleNamespace(take_docked_widget=lambda widget: False)
    monkeypatch.setattr(UIPluginRegistry, "get_instance", lambda: registry)
    pages = WorkspacePageHost()
    info = SimpleNamespace(metadata={"team_only": True})
    context = {"window_id": "closed", "team_run_id": "run"}
    loaded, parked = QWidget(), QWidget()
    pages._loaded["tasks"] = (info, loaded, context)
    pages._parked["history", "closed", "run"] = (info, parked, context)
    pages._team_views["closed"] = ("tasks", "run", {})

    pages.release_team_window("closed")
    assert not (pages._team_views or pages._loaded or pages._parked)
    for widget in (loaded, parked):
        QCoreApplication.sendPostedEvents(widget, QEvent.Type.DeferredDelete)
        assert sip.isdeleted(widget)
