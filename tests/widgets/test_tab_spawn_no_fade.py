# -*- coding: utf-8 -*-
"""标签页激活路径：程序化建页跳过旧页淡出快照，用户点击仍走淡出。"""
from unittest.mock import MagicMock

from app.widgets.tab_manager_window import TabManagerWindow


class _Harness:
    """普通 Python 载体：只绑定被测方法，不构造 QWidget。"""

    _activate_content_page = TabManagerWindow._activate_content_page

    def __init__(self, suppress: bool):
        self._content_area = MagicMock()
        self._suppress_tab_fade = suppress


def test_programmatic_activation_skips_fade_overlay():
    """新建/分支标签页由程序激活：直接切页，不抓旧页整页快照。"""
    h = _Harness(True)
    h._activate_content_page("new-window")
    h._content_area.setCurrentWidget.assert_called_once_with("new-window")
    h._content_area.set_current_widget_faded.assert_not_called()


def test_user_activation_keeps_fade_overlay():
    """用户点击页签：保留淡出过渡。"""
    h = _Harness(False)
    h._activate_content_page("clicked-window")
    h._content_area.set_current_widget_faded.assert_called_once_with("clicked-window")
    h._content_area.setCurrentWidget.assert_not_called()


class _FakeWindow:
    """add_window 的最小窗口替身。"""

    def __init__(self):
        self._current_project = ""
        self._team_agent_name = ""
        self._workbench_visible_memory = True
        self.windowTitleChanged = MagicMock()
        self.ai_state_changed = MagicMock()
        self.destroyed = MagicMock()
        self.setUpdatesEnabled = MagicMock()
        self.update = MagicMock()

    def windowTitle(self):
        return "t"


class _AddWindowHarness:
    """只绑定 add_window，Qt 依赖全部用 MagicMock。"""

    add_window = TabManagerWindow.add_window
    _suppress_fade_activation = TabManagerWindow._suppress_fade_activation

    def __init__(self):
        self._windows = []
        self._window_to_index = {}
        self._content_area = MagicMock()
        self._tab_panel = MagicMock()
        self._tab_panel.active_index = -1
        self._tab_panel.add_tab.return_value = 0
        self._suppress_add_activate = 0
        self.tabCountChanged = MagicMock()

    @staticmethod
    def _resolve_tab_team_id(_window):
        return ""

    @staticmethod
    def _sync_team_header_title(_window):
        return None

    @staticmethod
    def _member_time_text(_window):
        return ""

    @staticmethod
    def _on_window_destroyed(*_args):
        return None


def test_add_window_suppresses_fade_only_during_activation(monkeypatch):
    """add_window 激活新页时必须处于淡出抑制态，结束后立即复位。"""
    import app.widgets.tab_manager_window as tmw

    monkeypatch.setattr(tmw, "_update_tab_icon", lambda *a, **k: None)
    h = _AddWindowHarness()
    seen = []
    h._tab_panel.set_active_index = MagicMock(
        side_effect=lambda idx: seen.append(h._suppress_tab_fade)
    )

    h.add_window(_FakeWindow())

    assert seen == [True], "激活必须在抑制态内执行"
    assert h._suppress_tab_fade is False, "激活结束必须复位，不能在用户点击路径残留"


def test_add_window_restores_previous_suppress_value(monkeypatch):
    """嵌套调用：内层结束后必须恢复外层原值，而不是无脑置 False。"""
    import app.widgets.tab_manager_window as tmw

    monkeypatch.setattr(tmw, "_update_tab_icon", lambda *a, **k: None)
    h = _AddWindowHarness()
    h._suppress_tab_fade = True  # 模拟外层已处于抑制态

    h.add_window(_FakeWindow())

    assert h._suppress_tab_fade is True
