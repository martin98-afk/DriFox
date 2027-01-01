"""窗口现场属于本机 app_state。窗口位置保存和恢复统一用客户区坐标。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt5.QtCore import QRect, QSize

from plugins.qt_frontend.utils import app_restart
from plugins.qt_frontend.widgets import desktop_state
from plugins.qt_frontend.widgets.desktop_state import visible_rect
from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow


def test_window_state_stays_out_of_synced_settings():
    from plugins.foundation.utils.config import Settings

    settings = Settings.get_instance()
    for name in ("tab_manager_geometry", "tab_panel_width", "tab_panel_collapsed", "desktop_window"):
        assert not hasattr(settings, name)


@pytest.mark.parametrize("saved", [None, [], "bad", [0, 0, 100, -1], [True, 20, 600, 500], [2**50, 0, 1, 1]])
def test_first_launch_and_invalid_geometry(saved):
    assert visible_rect(saved, [QRect(100, 30, 1500, 1000)], QSize(600, 450)) == QRect(300, 130, 1100, 800)


def test_displays_changed():
    primary = QRect(0, 30, 1440, 870)
    left = QRect(-1920, -150, 1920, 1080)
    saved = [-1510, -40, 1300, 790]
    minimum = QSize(600, 450)
    assert visible_rect(saved, [primary, left], minimum) == QRect(*saved)
    assert visible_rect(saved, [primary], minimum) == QRect(70, 70, 1300, 790)
    assert visible_rect([900, -20, 1700, 1000], [primary], minimum) == primary
    assert visible_rect([1400, 880, 80, 80], [primary], minimum) == QRect(840, 450, 600, 450)


@pytest.fixture
def desktop(qtbot, monkeypatch):
    storage = {}
    monkeypatch.setattr(desktop_state, "base_state", SimpleNamespace(get=storage.get, set=storage.__setitem__))

    def launch():
        monkeypatch.setattr(TabManagerWindow, "_instance", None)
        win = TabManagerWindow.create_instance()
        qtbot.addWidget(win)
        win.enable_desktop_state()
        win.show()
        return win

    return storage, launch


def test_restart_round_trip_and_tray_reshow(desktop, qtbot):
    storage, launch = desktop
    win = launch()
    expected = QRect(31, 52, 690, 480)
    win.setGeometry(expected)
    qtbot.waitUntil(lambda: storage.get("desktop_window", {}).get("rect") == list(expected.getRect()))
    win.close()
    again = launch()
    assert again.geometry() == expected
    again.hide()
    again.setGeometry(45, 37, 680, 470)
    again.show()
    assert again.geometry() == QRect(45, 37, 680, 470)


@pytest.mark.parametrize("fullscreen", [False, True])
def test_maximized_and_fullscreen_restore_normal_bounds(desktop, qtbot, fullscreen):
    storage, launch = desktop
    win = launch()
    rect = QRect(20, 43, 675, 475)
    win.setGeometry(rect)
    if fullscreen:
        win.showFullScreen()
    else:
        win.showMaximized()
    qtbot.waitUntil(win.isFullScreen if fullscreen else win.isMaximized)
    win.close()
    assert storage["desktop_window"]["fullscreen" if fullscreen else "maximized"]
    again = launch()
    assert again.isFullScreen() if fullscreen else again.isMaximized()
    again.showNormal()
    assert again.geometry() == rect


def test_minimized_reopens_visible(desktop):
    _, launch = desktop
    win = launch()
    rect = QRect(20, 43, 675, 475)
    win.setGeometry(rect)
    win.showMinimized()
    win.close()
    again = launch()
    assert again.isVisible() and not again.isMinimized()
    assert again.geometry() == rect


def test_restart_flushes_before_process_launch(desktop, monkeypatch):
    storage, launch = desktop
    win = launch()
    win.setGeometry(20, 43, 675, 475)
    events = []
    monkeypatch.setattr(app_restart, "_release_single_instance_lock", lambda: events.append("release"))
    monkeypatch.setattr(app_restart, "_quit_current", lambda: events.append("quit"))
    monkeypatch.setattr(
        app_restart.subprocess, "Popen", lambda *a, **k: events.append(storage["desktop_window"]["rect"])
    )
    assert app_restart.restart_application()
    assert events == ["release", [20, 43, 675, 475], "quit"]


def test_startup_preserves_selection_until_loaded(desktop, monkeypatch):
    storage, launch = desktop
    storage["desktop_window"] = {"session_id": "last", "sidebar_collapsed": True, "workbench_visible": False}
    win = launch()
    win.close()
    assert storage["desktop_window"]["session_id"] == "last"
    view = SimpleNamespace(
        _current_session_id="draft",
        _is_new_chat_draft=True,
        _is_temp_scope=False,
        _create_new_session=Mock(),
        history_manager=SimpleNamespace(
            is_archiving=lambda sid: False, get_session_header=lambda sid, **kw: {"title": "test"}
        ),
    )
    win._draft_window = view
    monkeypatch.setattr(win, "get_current_window", lambda: view)

    def defer(sid):
        view._pending_history_load = SimpleNamespace(session_id=sid)
        return True

    monkeypatch.setattr(win, "defer_session_activation", defer)
    win._desktop_state.open_initial_session(view)
    assert win._sidebar_collapsed_by_scope["last"] is True
    assert win._wb_visible_by_scope["last"] is False
    win._do_save_geometry()
    assert storage["desktop_window"]["session_id"] == "last"
    view._pending_history_load = None
    win._do_save_geometry()
    assert storage["desktop_window"]["session_id"] == ""
    win._draft_window = None


@pytest.mark.parametrize("temporary", [True, False])
def test_deleted_session_falls_back_and_temp_session_never_persists(desktop, monkeypatch, temporary):
    storage, launch = desktop
    storage["desktop_window"] = {"session_id": "deleted"}
    win = launch()
    view = SimpleNamespace(
        _current_session_id="new",
        _is_new_chat_draft=True,
        _is_temp_scope=False,
        _create_new_session=Mock(),
        history_manager=SimpleNamespace(is_archiving=lambda sid: False, get_session_header=lambda sid, **kw: None),
    )
    win._draft_window = view
    monkeypatch.setattr(win, "get_current_window", lambda: view)
    navigate = Mock()
    monkeypatch.setattr(win, "defer_session_activation", navigate)
    win._desktop_state.open_initial_session(view)
    view._create_new_session.assert_called_once_with(defer_session_start_hook=True)
    navigate.assert_not_called()
    view._is_new_chat_draft = False
    view._is_temp_scope = temporary
    win._sidebar_collapsed_by_scope["new"] = False
    win._wb_visible_by_scope["new"] = True
    win._do_save_geometry()
    assert storage["desktop_window"]["session_id"] == ("" if temporary else "new")
    assert storage["desktop_window"]["workbench_visible"]
    assert not storage["desktop_window"]["sidebar_collapsed"]
    win._draft_window = None


def test_live_upgrade_captures_visible_history_without_replaying_startup(desktop, qtbot, monkeypatch):
    storage, _ = desktop
    monkeypatch.setattr(TabManagerWindow, "_instance", None)
    win = TabManagerWindow.create_instance()
    qtbot.addWidget(win)
    win.show()
    win.setGeometry(32, 54, 684, 478)
    win._first_window_ready = True
    view = SimpleNamespace(
        _current_session_id="opened",
        _displayed_session_id="opened",
        _is_new_chat_draft=True,
        _is_temp_scope=False,
    )
    monkeypatch.setattr(win, "get_current_window", lambda: view)
    storage["desktop_window"] = {"session_id": "old", "rect": [0, 0, 640, 480]}
    win._sidebar_collapsed_by_scope["opened"] = True
    win.enable_desktop_state()
    state = win._desktop_state
    win.enable_desktop_state()
    assert state is win._desktop_state and state.ready
    assert win.geometry() == QRect(32, 54, 684, 478)
    assert storage["desktop_window"]["rect"] == [32, 54, 684, 478]
    assert storage["desktop_window"]["session_id"] == "opened"
    assert storage["desktop_window"]["sidebar_collapsed"]


def test_disable_cancels_pending_saves_and_reenable_captures_current_view(desktop, monkeypatch):
    storage, launch = desktop
    item = desktop_state.base_settings().remember_desktop_state
    monkeypatch.setattr(item, "value", True)
    window = launch()
    view = SimpleNamespace(_current_session_id="first", _is_new_chat_draft=False, _is_temp_scope=False)
    monkeypatch.setattr(window, "get_current_window", lambda: view)
    state = window._desktop_state
    state.ready = True
    state.save()
    assert storage["desktop_window"]["session_id"] == "first"
    window.resize(672, 469)
    assert state.timer.isActive()
    item.value = False
    assert not state.timer.isActive()
    assert storage["desktop_window"] == {}
    view._current_session_id = "second"
    window.setGeometry(25, 30, 641, 500)
    window.activeTabChanged.emit(-1)
    window._do_save_geometry()
    assert not state.timer.isActive()
    assert storage["desktop_window"] == {}
    item.value = True
    assert storage["desktop_window"]["session_id"] == "second"
    assert storage["desktop_window"]["rect"] == [25, 30, 641, 500]


def test_disabled_ignores_saved_session_geometry_and_old_sidebar_preferences(desktop, monkeypatch):
    storage, launch = desktop
    cfg = desktop_state.base_settings()
    monkeypatch.setattr(cfg.remember_desktop_state, "value", False)
    monkeypatch.setattr(cfg.ui_sidebar_collapsed, "value", True)
    monkeypatch.setattr(cfg.ui_workbench_visible, "value", True)
    storage["desktop_window"] = {
        "rect": [31, 48, 664, 477],
        "maximized": True,
        "sidebar_collapsed": True,
        "workbench_visible": True,
        "session_id": "previous",
    }
    window = launch()
    window.complete_construction()
    assert window.geometry() != QRect(31, 48, 664, 477)
    assert not window.isMaximized() and not window._tab_panel._collapsed
    assert not window.is_workbench_visible()
    view = SimpleNamespace(_create_new_session=Mock(), _is_temp_scope=False)
    window._draft_window = view
    window._desktop_state.open_initial_session(view)
    view._create_new_session.assert_called_once_with(defer_session_start_hook=True)
    window._draft_window = None
    window.close()
    assert storage["desktop_window"] == {}


@pytest.mark.parametrize("disconnected", [False, True])
def test_stop_desktop_state_allows_duplicate_or_partial_teardown(desktop, qtbot, disconnected):
    from PyQt5 import sip

    storage, launch = desktop
    window = launch()
    state = window._desktop_state
    state.schedule()
    if disconnected:
        window.activeTabChanged.disconnect(state.schedule)
    window._desktop_state = None
    state.stop()
    state.stop()
    state.schedule()
    assert not state.timer.isActive()
    storage.clear()
    state.save()
    assert storage == {}
    qtbot.waitUntil(lambda: sip.isdeleted(state))
    state.stop()
