"""通过实际标题栏信号检查首拍、连续点击与同层切换。"""

import pytest
from PyQt5.QtCore import QEventLoop, QTimer
from PyQt5.QtWidgets import QWidget

from app.utils.motion import Animations
from app.widgets.tab_manager_window import CHAT_TAB_ID, TabManagerWindow, _ContentStack


@pytest.fixture
def window(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    monkeypatch.setattr(TabManagerWindow, "_instance", None)
    tm = TabManagerWindow.create_instance()
    qtbot.addWidget(tm)
    tm.complete_construction()
    tm.resize(1080, 700)
    tm.titleBar.add_tab("probe", "预览", closable=True)
    tm.show()
    qtbot.waitExposed(tm)
    return tm


def test_first_show_and_hide_do_not_leave_drag_throttling_enabled(qtbot, monkeypatch, qapp):
    from PyQt5.QtCore import QPoint
    from PyQt5.QtGui import QMoveEvent

    from app.utils import window_drag_state
    from app.widgets import tab_manager_window

    monkeypatch.setattr(tab_manager_window, "_IS_WINDOWS", False)
    monkeypatch.setattr(window_drag_state, "any_window_dragging", False)
    monkeypatch.setattr(TabManagerWindow, "_instance", None)
    tm = TabManagerWindow.create_instance()
    qtbot.addWidget(tm)
    tm.complete_construction()
    tm.show()
    assert not window_drag_state.any_window_dragging
    qapp.sendEvent(tm, QMoveEvent(tm.pos(), tm.pos()))
    assert not tm._window_dragging_timer.isActive()
    qapp.sendEvent(tm, QMoveEvent(tm.pos() + QPoint(8, 0), tm.pos()))
    assert window_drag_state.any_window_dragging and tm._window_dragging_timer.isActive()
    tm.hide()
    assert not window_drag_state.any_window_dragging
    assert not tm._window_dragging_timer.isActive()


def test_dispatch_does_not_wait_for_indicator_to_finish(window, qtbot, monkeypatch):
    calls = []
    tm = window
    monkeypatch.setattr(tm, "_on_replace_tab_clicked", calls.append)
    tm.titleBar._tabs["probe"].clicked.emit("probe")
    assert tm._tab_switch_timer.interval() <= 16
    qtbot.waitUntil(lambda: calls == ["probe"])
    assert tm.titleBar._indicator_ctl.running
    tm.titleBar._indicator_ctl._anim.stop()


def test_reentrant_dispatch_preserves_callback_order(window, qtbot, monkeypatch):
    tm = window
    calls = []
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)

    def first(name):
        calls.append(name)
        tm.titleBar._tabs[CHAT_TAB_ID].clicked.emit(CHAT_TAB_ID)
        # 插件槽可能打开嵌套事件循环，之前的操作尚未返回。
        loop = QEventLoop()
        QTimer.singleShot(10, loop.quit)
        loop.exec_()
        calls.append("returned")

    monkeypatch.setattr(tm, "_show_conversation_view", lambda: calls.append("chat"))
    monkeypatch.setattr(tm, "_on_replace_tab_clicked", first)
    tm.titleBar._tabs["probe"].clicked.emit("probe")
    qtbot.waitUntil(lambda: len(calls) >= 3)
    assert calls == ["probe", "returned", "chat"]
    assert not tm._tab_switch_timer.isActive()


def test_sibling_swap_never_exposes_middle_of_content(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    stack = _ContentStack()
    qtbot.addWidget(stack)
    stack.resize(1000, 500)
    stack.addWidget(QWidget())
    page = QWidget()
    stack.addWidget(page)
    stack.setCurrentIndex(1)
    stack.show()
    qtbot.waitExposed(stack)
    swaps = []
    stack.slide_swap(-1, lambda: swaps.append(page.x()))
    anim = stack._slide_anim
    for _ in range(2):
        for elapsed in range(0, anim.duration(), 8):
            anim.setCurrentTime(elapsed)
            assert abs(page.x()) <= 24
            assert stack.childAt(stack.rect().center()) is page
        anim.setCurrentTime(anim.duration())
    assert swaps == [24]
    assert page.geometry() == stack.rect()
    assert not stack.slide_in_progress()
