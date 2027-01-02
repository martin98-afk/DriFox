"""导航失败和会话归属发生变化时不能退回其他会话。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.session_backend.services import session_access


@pytest.mark.parametrize("mode", ["reopen", "display", "select"])
def test_navigation_rejects_mismatched_history(mode):
    history = Mock()
    for reader in (history.peek_session_record, history.get_session_by_session_id, history.prepare_session_open):
        reader.return_value = {"session_id": "other"}
    assert session_access.navigation_record("target", mode=mode, history=history) is None


def test_stale_manager_cannot_grant_access():
    backend = Mock(_ui_session_id="a")
    backend.session_manager.get_current_session.return_value = SimpleNamespace(session_id="a")
    backend.owns_session.return_value = False
    assert session_access.lifecycle_status(backend, "a") is None
    with pytest.raises(PermissionError):
        session_access.active_allowed(backend, "a", "stop", "request")
    backend.session_snapshot.assert_not_called()
    backend.owns_session.return_value = True
    backend._ui_session_id = "b"
    with pytest.raises(PermissionError):
        session_access.active_allowed(backend, "a", "send")
    backend.session_removal_busy.assert_not_called()


def test_rejected_activation_does_not_reload_or_raise(monkeypatch):
    from plugins.qt_frontend.capabilities import conversation, history_core, ui_core
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    win = Mock()
    tabs = Mock()
    tabs.activate_session_window.return_value = False
    monkeypatch.setattr(TabManagerWindow, "get_instance", lambda: tabs)
    monkeypatch.setattr(ui_core, "_resolve_tab_window", lambda: tabs)
    monkeypatch.setattr(ui_core, "_live_session", lambda *_, **kwargs: win)
    assert not history_core._session_manage(win)["select"]("a")
    assert not conversation._session_focus(win)("w", "a")
    win._load_session_from_record.assert_not_called()
    tabs.spawn_tab.assert_not_called()
    win.window.assert_not_called()


def test_focus_cannot_use_stale_window_membership(monkeypatch):
    from plugins.qt_frontend.capabilities import conversation, ui_core

    win = SimpleNamespace(
        backend=SimpleNamespace(owns_session=lambda sid: False),
        session_manager=SimpleNamespace(get_current_session=lambda: SimpleNamespace(session_id="moved")),
    )
    tabs = Mock()
    monkeypatch.setattr(ui_core, "_resolve_tab_window", lambda: tabs)
    monkeypatch.setattr(ui_core, "_resolve_window_by_id", lambda wid: win)
    assert not conversation._session_focus(win)("w", "moved")
    tabs.activate_session_window.assert_not_called()
