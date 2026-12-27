"""通过实际标题栏信号检查首拍、连续点击与同层切换。"""

import pytest
from PyQt5.QtCore import QEventLoop, QTimer
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.utils.motion import Animations
from plugins.qt_frontend.widgets.tab_manager_window import CHAT_TAB_ID, TabManagerWindow, _ContentStack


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

    from plugins.qt_frontend.utils import window_drag_state
    from plugins.qt_frontend.widgets import tab_manager_window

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
    assert not calls and tm._tab_switch_timer.interval() == 0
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


def test_layout_correction_keeps_current_indicator_frame(qtbot, monkeypatch):
    from PyQt5.QtCore import QRect

    from plugins.qt_frontend.widgets.custom_title_bar import TabIndicatorController

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    host = QWidget()
    qtbot.addWidget(host)
    host.resize(520, 48)
    ctl = TabIndicatorController(host, host, lambda: None)
    host.show()
    ctl.move_to(QRect(8, 8, 70, 28), animate=False)
    ctl.move_to(QRect(160, 8, 72, 28), animate=True)
    ctl._anim.setCurrentTime(80)
    before = ctl.indicator.geometry()
    target = QRect(230, 8, 120, 28)
    ctl.move_to(target, animate=False)
    assert ctl.indicator.geometry() == before
    assert ctl._anim.duration() - ctl._anim.currentTime() <= ctl.ANIM_MS - 80
    ctl._anim.setCurrentTime(ctl._anim.duration())
    assert ctl.indicator.geometry() == target
    ctl.move_to(before, animate=True)
    assert ctl._anim.duration() == ctl.ANIM_MS
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    ctl.move_to(target, animate=True)
    assert not ctl.running and ctl.indicator.geometry() == target


def test_tab_press_color_and_release_without_moving_content(qtbot, monkeypatch):
    from PyQt5.QtCore import Qt

    from plugins.qt_frontend.widgets.custom_title_bar import CustomTabButton

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    tab = CustomTabButton("chat", "聊天")
    qtbot.addWidget(tab)
    tab.show()
    qtbot.waitExposed(tab)
    tab.set_hover(False)
    tab._anim_hover.setCurrentTime(tab._anim_hover.duration())
    normal = tab.grab().toImage()
    rect = tab._label.geometry()
    with qtbot.waitSignal(tab.clicked):
        qtbot.mousePress(tab, Qt.LeftButton)
    pressed = tab.grab().toImage()
    assert pressed != normal
    qtbot.mouseRelease(tab, Qt.LeftButton)
    anim = tab._press_fade
    anim.setCurrentTime(anim.duration() // 3)
    middle = tab.grab().toImage()
    assert middle != pressed and middle != normal
    anim.setCurrentTime(anim.duration())
    assert tab._label.geometry() == rect and tab.grab().toImage() == normal
    qtbot.mousePress(tab, Qt.LeftButton)
    tab.hide()
    assert not tab._press_t and not anim.state()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    tab.show()
    qtbot.mouseClick(tab, Qt.LeftButton)
    assert not tab._press_t and not anim.state()
