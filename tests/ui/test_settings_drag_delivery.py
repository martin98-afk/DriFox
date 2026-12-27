"""工作台拖动时，只在设置实际打开时同步最新的窗格几何。"""

import pytest

pytestmark = pytest.mark.ui


def test_workbench_drag_coalesces_pending_geometry(ui_app, qtbot, monkeypatch):
    window, chat = ui_app["tm"], ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    frame = window._workbench_frame
    index = window._splitter.indexOf(frame)
    assert index > 0
    calls = []
    monkeypatch.setattr(window, "_settings_drag_timer", None, raising=False)
    monkeypatch.setattr(window, "_sync_settings_host_geometry", lambda: calls.append(frame.width()))
    monkeypatch.setattr(window, "_settings_fullwindow_active", False)
    for active in (False, True):
        calls.clear()
        window._settings_fullwindow_active = active
        for pos in range(100):
            window._on_splitter_manually_moved(pos, index)
        assert not calls
        ui_app["app"].processEvents()
        assert calls == ([frame.width()] if active else [])
    window._settings_drag_timer.deleteLater()
