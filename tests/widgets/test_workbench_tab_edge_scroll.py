"""工作台横向拖动跨越视口，含反向、失去抓取与关闭动效。"""

import pytest
from PyQt5.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt5.QtGui import QMouseEvent
from PyQt5.QtWidgets import QApplication, QWidget

from plugins.qt_frontend.utils.design_tokens import Animations
from tests.widgets.test_workbench_tab_drag import _make_panel, _stack_order


@pytest.fixture
def panel(qtbot, qapp):
    host, panel, _ = _make_panel()
    qtbot.addWidget(host)
    host.resize(640, 450)
    panel.setGeometry(0, 0, 480, 400)
    with panel.batch_tab_updates():
        for i in range(24):
            panel.open_card_tab(str(i), f"记录 {i:02}", QWidget(), activate=False)
    host.show()
    panel.set_current_tab(0)
    qapp.processEvents()
    panel._sync_tab_scroll()
    assert panel._tab_scroll.horizontalScrollBar().maximum() > 0
    yield panel


def _send(button, kind, point):
    local = QPointF(button.mapFromGlobal(point))
    pressed = Qt.LeftButton if kind != QEvent.MouseMove else Qt.NoButton
    held = Qt.LeftButton if kind != QEvent.MouseButtonRelease else Qt.NoButton
    event = QMouseEvent(kind, local, QPointF(point), pressed, held, Qt.NoModifier)
    QApplication.sendEvent(button, event)


def _drag_right(panel):
    view = panel._tab_scroll.viewport()
    btn = panel._tab_buttons[0]
    _send(btn, QEvent.MouseButtonPress, btn.mapToGlobal(btn.rect().center()))
    assert btn._press_t > 0
    right = view.mapToGlobal(QPoint(view.width() - 2, view.height() // 2))
    _send(btn, QEvent.MouseMove, right)
    return btn, view, right


@pytest.mark.parametrize("motion", [False, True])
def test_hold_at_edge_reaches_last_tab_and_drops(panel, qtbot, monkeypatch, motion):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: motion)
    btn, view, right = _drag_right(panel)
    bar = panel._tab_scroll.horizontalScrollBar()
    state = panel._tab_drag
    initial = state["target"]
    # 不再发送移动事件，真实计时器仍须滚动，拖动页签和指针的相对位置不变。
    qtbot.waitUntil(lambda: bar.value() > 0, timeout=3000)
    assert btn.mapToGlobal(QPoint(state["offset"], 0)).x() == right.x()
    assert state["backplate"].geometry() == btn.geometry()
    for _ in range(200):
        if not panel._drag_scroll.isActive():
            break
        panel._scroll_drag_edge()
    assert not panel._drag_scroll.isActive()
    assert bar.value() == bar.maximum()
    assert initial < state["target"] == len(panel._tab_buttons) - 1
    assert btn.visibleRegion() and not panel._indicator_ctl.indicator.isVisible()
    _send(btn, QEvent.MouseButtonRelease, right)
    assert not panel._drag_scroll.isActive()
    if motion:
        qtbot.waitUntil(lambda: panel._tab_drag is None, timeout=3000)
    assert panel._tab_drag is None
    assert panel._tab_order == _stack_order(panel)
    assert panel._tab_buttons[-1] is btn and panel.current_tab_id() == btn.tab_id
    assert panel._indicator_ctl.indicator.geometry() == btn.geometry()


@pytest.mark.parametrize("cancel", ["hide", "ungrab", "deactivate"])
def test_drag_reverses_stops_and_restores_scroll_on_cancel(panel, cancel):
    btn, view, right = _drag_right(panel)
    bar = panel._tab_scroll.horizontalScrollBar()
    initial_order = list(panel._tab_order)
    for _ in range(10):
        panel._scroll_drag_edge()
    middle = bar.value()
    assert middle > 0
    _send(btn, QEvent.MouseMove, view.mapToGlobal(QPoint(2, 10)))
    panel._scroll_drag_edge()
    assert 0 < bar.value() < middle
    _send(btn, QEvent.MouseMove, view.mapToGlobal(view.rect().center()))
    assert not panel._drag_scroll.isActive()
    _send(btn, QEvent.MouseMove, right)
    assert panel._drag_scroll.isActive()
    if cancel == "hide":
        panel.hide()
    else:
        QApplication.sendEvent(btn, QEvent(QEvent.UngrabMouse if cancel == "ungrab" else QEvent.WindowDeactivate))
    assert not panel._drag_scroll.isActive() and panel._tab_drag is None
    assert bar.value() == 0
    assert panel._tab_order == initial_order == _stack_order(panel)


def test_one_slot_move_does_not_read_distant_geometry(panel, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    btn = panel._tab_buttons[0]
    _send(btn, QEvent.MouseButtonPress, btn.mapToGlobal(btn.rect().center()))
    panel._begin_tab_drag(panel._tab_drag)
    distant = panel._tab_buttons[-1]
    monkeypatch.setattr(distant, "x", lambda: pytest.fail("相邻让位读取了屏外页签的位置"))
    panel._set_tab_drag_target(panel._tab_drag, 1)
    panel._tab_shift.setCurrentTime(panel._tab_shift.duration() // 2)
    mid = panel._tab_buttons[1].x()
    panel._set_tab_drag_target(panel._tab_drag, 2)
    assert panel._tab_buttons[1].x() == mid
    panel._finish_tab_drag()


@pytest.mark.parametrize("motion", [False, True])
def test_release_at_edge_stops_scrolling_and_clears_press(panel, qtbot, monkeypatch, motion):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: motion)
    btn, _, right = _drag_right(panel)
    assert panel._drag_scroll.isActive()
    _send(btn, QEvent.MouseButtonRelease, right)
    assert not panel._drag_scroll.isActive()
    if motion:
        qtbot.waitUntil(lambda: panel._tab_drag is None and btn._press_t == 0, timeout=3000)
    assert panel._tab_drag is None and btn._press_t == 0
