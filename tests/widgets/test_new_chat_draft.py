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
        self._input_focus_calls = 0

    def set_temp_scope(self, enabled):
        self.temp_scope_calls.append(bool(enabled))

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


def test_enter_new_chat_reuses_single_draft(tm, monkeypatch):
    """多次点击新建对话只保留一份草稿，且不生成标签页。"""
    created = _patch_window_class(monkeypatch)

    first = tm.enter_new_chat()
    assert first is not None
    assert created == [first]
    assert tm._windows == [], "草稿不应进入标签页列表"
    assert tm._tab_panel.count == 0
    assert tm._tab_panel.active_index == -1
    assert tm.get_current_window() is first

    second = tm.enter_new_chat(temp_scope=True)
    assert second is first, "再次新建对话必须回到同一份草稿"
    assert len(created) == 1
    assert tm._windows == []
    assert first.temp_scope_calls == [False, True]


def test_promote_draft_creates_tab(tm, monkeypatch):
    """草稿发出首条消息 → 转正为标签页并进入左侧列表。"""
    _patch_window_class(monkeypatch)
    draft = tm.enter_new_chat()

    idx = tm.promote_draft(draft)
    assert idx == 0
    assert tm._windows == [draft]
    assert tm._tab_panel.count == 1
    assert tm._tab_panel.active_index == 0
    assert tm._draft_window is None
    assert tm.get_current_window() is draft
    assert getattr(draft, "_is_new_chat_draft", True) is False

    # 转正后再点新建对话会创建新的唯一草稿，而不是复用已转正的标签页
    next_draft = tm.enter_new_chat()
    assert next_draft is not None and next_draft is not draft
    assert tm._windows == [draft]
    assert tm._tab_panel.count == 1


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


def test_closing_last_tab_returns_to_draft(tm, monkeypatch):
    """关闭最后一个标签页后回到已有草稿，而不是显示空状态页。"""
    _patch_window_class(monkeypatch)
    tab_window = tm.enter_new_chat()
    tm.promote_draft(tab_window)
    draft = tm.enter_new_chat()
    assert draft is not tab_window

    tm._close_window_at(0)

    assert tm._windows == []
    assert tm.get_current_window() is draft
    assert tm._tab_panel.count == 0
