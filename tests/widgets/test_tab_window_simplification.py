"""单窗口会话切换、关闭计时器和刷新合并回归。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt5 import sip
from PyQt5.QtCore import QCoreApplication, QEvent, QObject, QTimer
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow


class _Host(QObject):
    _on_replace_tab_clicked = TabManagerWindow._on_replace_tab_clicked
    _refresh_titlebar_cards = TabManagerWindow._refresh_titlebar_cards
    _on_session_bound = TabManagerWindow._on_session_bound
    _apply_session_bound_sync = TabManagerWindow._apply_session_bound_sync
    _schedule_replace_close = TabManagerWindow._schedule_replace_close
    _cancel_replace_timer = TabManagerWindow._cancel_replace_timer
    _on_replace_close_timeout = TabManagerWindow._on_replace_close_timeout
    detach_replace_tab = TabManagerWindow.detach_replace_tab
    _on_open_session_record = TabManagerWindow._on_open_session_record
    activate_session_window = TabManagerWindow.activate_session_window
    spawn_tab = TabManagerWindow.spawn_tab

    def _single_view(self):
        return self._view

    get_current_window = _single_view

    def _current_scope_key(self):
        return self.scope

    def __init__(self):
        super().__init__()
        self._sync_plugin_titlebar_tabs = Mock()
        self._replace_timers = {}
        self._has_other_visible_full = Mock(return_value=False)
        self.scope = "current"
        self._replace_open = {}
        self._replace_active = {}
        self._plugin_titlebar_tab_ids = set()
        self._activate_remaining_replace_card = Mock()
        self._schedule_replace_highlight = Mock()
        self.titleBar = Mock()
        self.titleBar._tabs = {}
        self._sync_titlebar_list = Mock()
        self._set_replace_active = Mock()
        self._content_stack = Mock()
        self._settings_fullwindow_active = False
        self._direction_between = Mock(return_value=1)
        self._activity_strip = Mock()
        self._view = SimpleNamespace()
        self._current_view_session_id = lambda: "current"
        self.isVisible = lambda: True
        self._ensure_view_registered = Mock(return_value=0)
        self.defer_session_activation = Mock(return_value=False)
        self._bind_session = Mock(return_value=None)


@pytest.mark.parametrize("expire", [False, True])
def test_replace_debounce_releases_qt_timers(qapp, expire):
    host = _Host()
    host._has_other_visible_full.return_value = True
    for _ in range(4):
        host._schedule_replace_close("settings")
        timer = host._replace_timers["settings"]
        host._schedule_replace_close("settings")
        assert host._replace_timers["settings"] is timer
        if expire:
            timer.timeout.emit()
        else:
            host._cancel_replace_timer("settings")
        assert not host._replace_timers
        QCoreApplication.sendPostedEvents(timer, QEvent.Type.DeferredDelete)
        assert sip.isdeleted(timer)
    assert not host.findChildren(QTimer)


def test_explicit_reselect_cancels_pending_history_jump(qapp):
    host = _Host()
    view = host._view
    view._pending_history_load = SimpleNamespace(session_id="previous")
    view._loading_session_id = "previous"
    view._pending_history_message_id = "stale"
    assert host.spawn_tab(view, session_record={"session_id": "current"}) is view
    assert view._pending_history_load is None
    assert view._loading_session_id == ""
    assert "_pending_history_message_id" not in vars(view)
    host._activity_strip.set_active_session.assert_called_once_with("current")


def test_failed_workspace_selection_does_not_repeat_bind(qapp):
    host = _Host()
    host._on_open_session_record({"session_id": "missing", "project": "demo"})
    host._bind_session.assert_called_once_with("missing")


@pytest.mark.parametrize("permanent", [False, True])
def test_expired_active_card_releases_all_scopes_and_activates_once(qapp, permanent):
    host = _Host()
    host._replace_open = {"current": {"keep": "keep", "x": "x"}, "other": {"x": "x"}}
    host._replace_active = {"current": "x", "other": "x"}
    host._plugin_titlebar_tab_ids = {"x"} if permanent else set()
    host._schedule_replace_close("x")
    timer = host._replace_timers["x"]
    timer.timeout.emit()
    assert host._replace_open == {"current": {"keep": "keep"}, "other": {}}
    assert host._replace_active == {"current": None, "other": None}
    host._activate_remaining_replace_card.assert_called_once_with()
    if permanent:
        host.titleBar.remove_tab.assert_not_called()
    else:
        host.titleBar.remove_tab.assert_called_once_with("x", reactivate=False)
    QCoreApplication.sendPostedEvents(timer, QEvent.Type.DeferredDelete)
    assert sip.isdeleted(timer)


def test_bound_events_refresh_titlebar_once_per_turn(qapp):
    host = _Host()
    for _ in range(5):
        host._on_session_bound({})
    host._sync_plugin_titlebar_tabs.assert_not_called()
    qapp.processEvents()
    host._sync_plugin_titlebar_tabs.assert_called_once_with()
    host._on_session_bound({})
    qapp.processEvents()
    assert host._sync_plugin_titlebar_tabs.call_count == 2


def test_destroyed_draft_releases_only_current_window(qapp):
    host = TabManagerWindow.__new__(TabManagerWindow)
    QWidget.__init__(host)
    host._windows = []
    first, second = QWidget(), QWidget()
    host.adopt_draft_window(first)
    host.adopt_draft_window(second)
    sip.delete(first)
    assert host._draft_window is second
    sip.delete(second)
    assert host._draft_window is None
    assert not host._draft_active


def test_titlebar_rebuild_takes_one_registry_snapshot(qapp, monkeypatch):
    registry = Mock()
    registry.get_floating_cards.return_value = {}
    monkeypatch.setattr("plugins.qt_frontend.ui_plugin_registry.UIPluginRegistry.get_instance", lambda: registry)
    host = _Host()
    host._replace_open["current"] = {f"card-{i}": str(i) for i in range(20)}
    host._refresh_titlebar_cards()
    assert host.titleBar.add_tab.call_count == 20
    registry.get_floating_cards.assert_called_once_with()


@pytest.mark.parametrize("switch_session", [False, True])
def test_titlebar_animation_keeps_original_session(qapp, monkeypatch, switch_session):
    from plugins.qt_frontend.widgets import tab_manager_window as tabs
    from plugins.qt_frontend.widgets.cards.card_manager import CardManager, GLOBAL_WINDOW_ID

    manager = Mock()
    monkeypatch.setattr(CardManager, "get_instance", lambda: manager)
    monkeypatch.setattr(tabs.Animations, "motion_enabled", lambda: True)
    host = _Host()
    host._content_stack.currentIndex.return_value = 1
    host._content_stack.slide_in_progress.return_value = False
    host._replace_open["current"] = {"diff_viewer": "差异", "settings": "设置"}
    host._replace_active["current"] = "diff_viewer"
    host._on_replace_tab_clicked("settings")
    swap = host._content_stack.slide_swap.call_args.kwargs["swap"]
    # 新会话可能也选中了同名内置页签，旧动画不能再去隐藏它的其它卡片。
    host.titleBar._active_id = "settings"
    if switch_session:
        host.scope = "other"
    swap()
    if switch_session:
        manager.hide_card.assert_not_called()
        manager.show_card.assert_not_called()
        host._set_replace_active.assert_not_called()
    else:
        manager.hide_card.assert_called_once_with("diff_viewer", GLOBAL_WINDOW_ID)
        manager.show_card.assert_called_once_with("settings", GLOBAL_WINDOW_ID)
        host._set_replace_active.assert_called_once_with("settings")
