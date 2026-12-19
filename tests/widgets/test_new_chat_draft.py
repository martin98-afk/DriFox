# -*- coding: utf-8 -*-
"""唯一新建页草稿：点击新建对话只进入同一份草稿，发送消息后才生成标签页。"""

from unittest.mock import MagicMock

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent, pyqtSignal
from PyQt5.QtWidgets import QWidget

from app.widgets.tab_manager_window import TabManagerWindow


class _DummyWindow(QWidget):
    """草稿/标签页窗口替身：覆盖 add_window 与切换路径读取的窗口接口。"""

    windowTitleChanged = pyqtSignal(str)
    ai_state_changed = pyqtSignal(str)

    def __init__(self, *a, **k):
        super().__init__()
        self._window_id = f"draft-{id(self)}"
        self._current_project = "默认项目"
        self._team_agent_name = ""
        self._workbench_visible_memory = False
        self.temp_scope_calls = []
        self.create_session_calls = []
        self._input_focus_calls = 0

    def set_temp_scope(self, enabled):
        self.temp_scope_calls.append(bool(enabled))

    def _create_new_session(self, *args, **kwargs):
        self.create_session_calls.append(dict(kwargs))

    def windowTitle(self):
        return "新对话"


@pytest.fixture
def tm(qapp):
    from app.tray_manager import TrayManager

    TabManagerWindow._instance = None
    TrayManager.get_instance()._tab_manager_window = None
    inst = TabManagerWindow.create_instance()
    inst.complete_construction()
    yield inst
    try:
        inst.hide()
        inst.setParent(None)
        inst.deleteLater()
    except RuntimeError:
        pass
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    QCoreApplication.processEvents()
    TabManagerWindow._instance = None
    TrayManager.get_instance()._tab_manager_window = None
    try:
        from app.widgets.cards import global_card_controller as _gcc

        _gcc._controller = None
    except Exception:
        pass


def _patch_window_class(monkeypatch):
    import app.main_widget as mw_mod

    created = []

    def _make(*a, **k):
        w = _DummyWindow()
        created.append(w)
        return w

    monkeypatch.setattr(mw_mod, "OpenAIChatToolWindow", _make)
    return created


def test_enter_new_chat_reuses_single_view(tm, monkeypatch):
    """单窗口化：多次点击新建对话都在唯一视图上就地新建会话，不再创建新窗口/草稿窗口。"""
    created = _patch_window_class(monkeypatch)
    view = _DummyWindow()
    tm.adopt_draft_window(view)

    first = tm.enter_new_chat()
    assert first is view
    assert created == [], "单窗口化后不再创建新的 OpenAIChatToolWindow"
    assert view.create_session_calls == [{"close_history": True, "force_in_place": True}]
    assert tm.get_current_window() is view

    second = tm.enter_new_chat(temp_scope=True)
    assert second is view, "再次新建对话必须回到同一视图"
    assert len(view.create_session_calls) == 2
    assert view.temp_scope_calls[-1] is True
    assert created == []


def test_enter_new_chat_noop_on_blank_new_page(tm, monkeypatch):
    """已在空白新建页重复点「新建」为幂等：不再重建会话/重刷欢迎卡片。"""
    from types import SimpleNamespace

    _patch_window_class(monkeypatch)
    view = _DummyWindow()
    session = SimpleNamespace(messages=[{"role": "user", "content": "hi"}])
    view.session_manager = SimpleNamespace(get_current_session=lambda: session)
    tm.adopt_draft_window(view)

    first = tm.enter_new_chat()  # 当前会话有消息 → 正常新建
    assert first is view
    assert view.create_session_calls == [{"close_history": True, "force_in_place": True}]

    # 新建后处于空白新建页：再点「新建」应短路，不再重建会话
    session.messages = []
    second = tm.enter_new_chat()
    assert second is view
    assert len(view.create_session_calls) == 1


def test_promote_draft_registers_single_view(tm, monkeypatch):
    """草稿发首条消息 → promote 登记为唯一对话视图；不再新增标签行（标签行=活动会话条）。"""
    created = _patch_window_class(monkeypatch)
    view = _DummyWindow()
    tm.adopt_draft_window(view)

    idx = tm.promote_draft(view)
    assert idx == 0
    assert tm._windows == [view]
    assert tm._draft_window is None
    assert tm.get_current_window() is view
    assert getattr(view, "_is_new_chat_draft", True) is False
    assert tm._tab_panel.count == 0, "标签行由活动会话条驱动，不再随窗口生成"
    assert created == []
def test_adopt_draft_window_shows_without_tab(tm):
    """启动首窗作为唯一新建页草稿显示：不占标签行、左侧列表为空。"""
    first = _DummyWindow()
    tm.adopt_draft_window(first)

    assert tm._windows == []
    assert tm._tab_panel.count == 0
    assert tm._tab_panel.active_index == -1
    assert tm.get_current_window() is first
    assert tm._content_area.currentWidget() is first
    assert first._is_new_chat_draft is True


def test_new_tab_requested_routes_to_draft(tm, monkeypatch):
    """「新建对话 / 新建临时对话页」入口都走唯一草稿。"""
    calls = []
    monkeypatch.setattr(tm, "enter_new_chat", lambda **kw: calls.append(kw) or "draft")
    tm._first_window_ready = True

    tm._on_new_tab_requested()
    tm._on_new_tab_requested(temp_scope=True)

    assert calls == [{"temp_scope": False}, {"temp_scope": True}]


def test_pending_new_tab_keeps_temp_scope(tm, monkeypatch):
    """壳期排队的新建请求在 ready 补执行时保留临时态。"""
    calls = []
    monkeypatch.setattr(tm, "enter_new_chat", lambda **kw: calls.append(kw))
    tm._first_window_ready = False
    tm._pending_new_tab_request = False

    tm._on_new_tab_requested(temp_scope=True)
    assert calls == []
    assert tm._pending_new_tab_request is True

    tm._mark_first_window_ready()
    assert calls == [{"temp_scope": True}]


def test_closing_last_tab_resets_single_view(tm, monkeypatch):
    """单窗口化：关闭唯一视图的「标签」不会销毁视图，而是就地新建会话。"""
    _patch_window_class(monkeypatch)
    view = _DummyWindow()
    tm.adopt_draft_window(view)
    tm.promote_draft(view)

    tm._close_window_at(0)

    assert tm._windows == [view], "唯一对话视图不可销毁"
    assert tm.get_current_window() is view
    assert len(view.create_session_calls) == 1
    assert view.create_session_calls[-1] == {"close_history": True, "force_in_place": True}
