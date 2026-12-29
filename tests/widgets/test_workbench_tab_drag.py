# -*- coding: utf-8 -*-
"""工作台页签拖拽排序：_reorder_tab 同步 _tab_order / stack / 当前选中页签。"""

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.widgets.workbench_panel import WorkbenchPanel


class _Host(QWidget):
    def __init__(self):
        super().__init__()
        self._window_id = "drag-win"
        self.workbench_panel = None

    def is_workbench_visible(self):
        return True

    def set_workbench_visible(self, visible):
        pass


def _make_panel():
    host = _Host()
    panel = WorkbenchPanel(host)
    host.workbench_panel = panel
    widgets = {}
    for cid, label in (("a", "A"), ("b", "B"), ("c", "C")):
        w = QWidget()
        widgets[cid] = w
        panel.open_card_tab(cid, label, w)
    return host, panel, widgets


def _stack_order(panel):
    out = []
    for i in range(panel._stack.count()):
        w = panel._stack.widget(i)
        for cid, entry in panel._card_tabs.items():
            if entry["widget"] is w:
                out.append(cid)
                break
    return out


def test_reorder_tab_keeps_order_and_current(qapp):
    host, panel, widgets = _make_panel()
    try:
        assert panel._tab_order == ["a", "b", "c"]
        assert panel.current_tab_id() == "c"
        assert _stack_order(panel) == ["a", "b", "c"]

        # 把末尾的 c 拖到最前：当前页签仍是 c，stack 顺序与 _tab_order 对齐
        assert panel._reorder_tab("c", 0) is True
        assert panel._tab_order == ["c", "a", "b"]
        assert _stack_order(panel) == ["c", "a", "b"]
        assert panel._tab_ids == ["c", "a", "b"]
        assert panel.current_tab_id() == "c"
        assert panel._stack.currentWidget() is widgets["c"]

        # 把 b（末尾）拖到中间
        assert panel._reorder_tab("b", 1) is True
        assert panel._tab_order == ["c", "b", "a"]
        assert _stack_order(panel) == ["c", "b", "a"]
        assert panel.current_tab_id() == "c"

        # 原位放置：无操作
        assert panel._reorder_tab("c", 0) is False

        # 切到另一个页签再拖当前页签，选中跟随 tab_id
        panel.set_current_tab(panel._tab_id_index("a"), user=True)
        assert panel.current_tab_id() == "a"
        assert panel._reorder_tab("a", 0) is True
        assert panel._tab_order == ["a", "c", "b"]
        assert panel.current_tab_id() == "a"
        assert panel._stack.currentWidget() is widgets["a"]
    finally:
        host.deleteLater()
        panel.deleteLater()


def test_click_keeps_tab_pointing_hand(qtbot):
    host, panel, _ = _make_panel()
    qtbot.addWidget(host)
    host.show()
    btn = panel._tab_buttons[0]
    assert btn.cursor().shape() == Qt.PointingHandCursor
    qtbot.mouseClick(btn, Qt.LeftButton)
    assert panel.current_tab_id() == "a"
    assert panel._tab_drag is None
    assert btn.cursor().shape() == Qt.PointingHandCursor


def test_drag_flow_moves_tab_with_animation(qapp, monkeypatch):
    from PyQt5.QtCore import QPoint

    from plugins.qt_frontend.utils.design_tokens import Animations

    monkeypatch.setattr(Animations, "motion_enabled", classmethod(lambda cls: True))
    host, panel, widgets = _make_panel()
    try:
        host.resize(700, 500)
        panel.setGeometry(0, 0, 640, 400)
        host.show()
        qapp.processEvents()
        panel._sync_tab_scroll()
        qapp.processEvents()
        assert len(panel._tab_buttons) == 3
        btn_a = panel._tab_buttons[0]
        assert btn_a.tab_id == "a"
        panel.set_current_tab(0, user=True)
        state = {
            "btn": btn_a,
            "tab_id": "a",
            "start": btn_a.mapToGlobal(btn_a.rect().center()),
            "active": False,
            "settling": False,
            "target": -1,
        }
        panel._tab_drag = state
        panel._begin_tab_drag(state)
        assert state["active"] is True
        assert btn_a.cursor().shape() == Qt.ClosedHandCursor
        assert state.get("placeholder") is not None
        assert state["target"] == 0

        # 拖到最右：跨过 b、c 的中心 → 目标下标 2，并生成让位动画
        right_global = panel._tab_host.mapToGlobal(QPoint(panel._tab_host.width() - 1, 10))
        start_x = panel._tab_drop_indicator.x()
        panel._update_tab_drag(right_global)
        assert state["target"] == 2
        motion = panel._drop_motion
        motion.setCurrentTime(motion.duration() // 2)
        panel._tab_shift.setCurrentTime(panel._tab_shift.duration() // 2)
        midway = [b.x() for b in state["others"]]
        mid_x = panel._tab_drop_indicator.x()
        assert start_x < mid_x < state["placeholder"].x()
        panel._update_tab_drag(panel._tab_host.mapToGlobal(QPoint(1, 10)))
        assert panel._tab_drop_indicator.x() == mid_x
        assert [b.x() for b in state["others"]] == midway
        assert state["target"] == 0
        panel._update_tab_drag(right_global)
        assert state["target"] == 2
        assert state["anims"], "其它页签应有让位目标"

        # 松手收拢并落位
        panel._settle_tab_drag()
        assert state["settling"] is True
        assert panel._tab_shift.state() == panel._tab_shift.Running
        panel._tab_shift.setCurrentTime(panel._tab_shift.duration() // 2)
        assert state["backplate"].geometry() == btn_a.geometry()
        panel._tab_shift.setCurrentTime(panel._tab_shift.duration())
        assert panel._tab_drag is None
        assert panel._tab_order == ["b", "c", "a"]
        assert panel._tab_buttons[-1] is btn_a
        assert btn_a.cursor().shape() == Qt.PointingHandCursor
        assert panel._tab_drop_indicator.isHidden()
        assert motion.state() == motion.Stopped
        assert _stack_order(panel) == ["b", "c", "a"]
        assert panel.current_tab_id() == "a"
    finally:
        panel.close()
        host.deleteLater()
        panel.deleteLater()


def test_reduced_motion_drops_without_waiting(qapp, monkeypatch):
    from PyQt5.QtCore import QPoint

    from plugins.qt_frontend.utils.design_tokens import Animations

    monkeypatch.setattr(Animations, "motion_enabled", classmethod(lambda cls: False))
    host, panel, _ = _make_panel()
    try:
        host.resize(700, 500)
        panel.setGeometry(0, 0, 640, 400)
        host.show()
        qapp.processEvents()
        btn = panel._tab_buttons[0]
        btn.unsetCursor()
        state = {"btn": btn, "tab_id": "a", "start": btn.mapToGlobal(btn.rect().center())}
        panel._tab_drag = state
        panel._begin_tab_drag(state)
        panel._update_tab_drag(panel._tab_host.mapToGlobal(QPoint(panel._tab_host.width() - 1, 10)))
        assert state["target"] == 2
        assert not state["anims"]
        panel._settle_tab_drag()
        assert not btn.testAttribute(Qt.WA_SetCursor)
        assert panel._tab_drag is None
        assert _stack_order(panel) == ["b", "c", "a"]
    finally:
        host.deleteLater()


def test_reorder_and_update_reuse_existing_tabs(qapp):
    host, panel, widgets = _make_panel()
    try:
        by_id = {btn.tab_id: btn for btn in panel._tab_buttons}
        panel._reorder_tab("c", 0)
        panel.open_card_tab("b", "更新标题", widgets["b"])
        panel.open_card_tab("d", "新标签", QWidget())
        panel.close_card_tab("a")
        assert panel._tab_ids == ["c", "b", "d"]
        assert panel._tab_buttons[:2] == [by_id["c"], by_id["b"]]
        assert by_id["b"].toolTip() == "更新标题"
        assert by_id["a"].parent() is None
        for i, button in enumerate(panel._tab_buttons):
            assert panel._tab_bar_layout.itemAt(i).widget() is button
    finally:
        host.deleteLater()


def test_tab_wheel_prefers_trackpad_pixels(qapp):
    from PyQt5.QtCore import QPoint, QPointF
    from PyQt5.QtGui import QWheelEvent

    from plugins.qt_frontend.widgets.workbench_panel import _TabScrollArea

    area = _TabScrollArea()
    bar = area.horizontalScrollBar()
    bar.setRange(0, 1000)
    bar.setValue(400)
    for pixel, expected in ((QPoint(-6, 1), 406), (QPoint(0, -7), 413), (QPoint(), 533)):
        event = QWheelEvent(
            QPointF(), QPointF(), pixel, QPoint(0, -120), Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False
        )
        area.wheelEvent(event)
        assert bar.value() == expected
        assert event.isAccepted()


def test_fast_drag_reuses_motion_and_finishes_before_next_press(qtbot, monkeypatch):
    from PyQt5.QtCore import QEvent, QPointF, QPropertyAnimation
    from PyQt5.QtGui import QMouseEvent

    from plugins.qt_frontend.utils.design_tokens import Animations

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    host, panel, _ = _make_panel()
    qtbot.addWidget(host)
    host.resize(700, 500)
    panel.setGeometry(0, 0, 640, 400)
    host.show()
    panel._sync_tab_scroll()

    def press(btn):
        pos = QPointF(btn.rect().center())
        event = QMouseEvent(QEvent.MouseButtonPress, pos, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
        panel.eventFilter(btn, event)
        panel._begin_tab_drag(panel._tab_drag)
        return panel._tab_drag

    initial = len(panel.findChildren(QPropertyAnimation))
    state = press(panel._tab_buttons[0])
    panel._set_tab_drag_target(state, 2)
    for _ in range(10):
        panel._set_tab_drag_target(state, 0)
        panel._set_tab_drag_target(state, 2)
    assert len(panel.findChildren(QPropertyAnimation)) <= initial + 3
    panel._settle_tab_drag()
    next_btn = panel._tab_buttons[1]
    next_btn.setCursor(Qt.OpenHandCursor)
    next_state = press(next_btn)
    assert panel._tab_order == _stack_order(panel) == ["b", "c", "a"]
    assert state["placeholder"].parent() is None and state["backplate"].parent() is None
    assert next_state["target"] == 0
    panel._set_tab_drag_target(next_state, 1)
    panel.hide()
    assert panel._tab_drag is None
    assert next_btn.cursor().shape() == Qt.OpenHandCursor
    assert next_state["placeholder"].parent() is None
    assert panel._tab_bar_layout.count() == 3
    assert panel._tab_order == _stack_order(panel) == ["b", "c", "a"]
