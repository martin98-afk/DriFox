"""走真实 Qt 事件分发和计时器，覆盖动画所有权及手势抢占。"""

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QPlainTextEdit, QScrollArea, QTableWidget, QWidget

from plugins.qt_frontend.utils import wheel_guard
from plugins.qt_frontend.utils.motion import Animations
from plugins.qt_frontend.utils.scroll_tuning import install_fast_wheel, set_anchored_value
from tests.utils.wheel_probe import send


@pytest.fixture(autouse=True)
def motion(qapp, monkeypatch):
    wheel_guard.install_guard(qapp)
    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: True))
    monkeypatch.setattr(type(qapp), "wheelScrollLines", staticmethod(lambda: 3))


def _area(parent=None):
    area = QScrollArea(parent)
    area.resize(340, 240)
    body = QWidget()
    body.setFixedSize(900, 4000)
    area.setWidget(body)
    area.show()
    area.verticalScrollBar().setSingleStep(20)
    return area


@pytest.fixture
def area(qtbot):
    widget = _area()
    qtbot.addWidget(widget)
    qtbot.waitExposed(widget)
    widget.verticalScrollBar().setValue(800)
    return widget


def test_lazy_reversal_anchor_drag_and_jump(area, qtbot):
    bar = area.verticalScrollBar()
    send(area, -120)
    assert 800 < bar.value() < 890
    wheel = area._drifox_fast_wheel_filter
    qtbot.wait(32)
    pivot = bar.value()
    send(area, 120)
    assert bar.value() < pivot
    set_anchored_value(area, bar.value() + 100)
    qtbot.waitUntil(lambda: wheel._anim_bar is None)
    assert bar.value() == pivot - 90 + 100
    send(area, -120)
    bar.setSliderDown(True)
    bar.setSliderDown(False)
    assert not wheel._timer.isActive()
    send(area, -120)
    bar.setValue(300)
    qtbot.waitUntil(lambda: not wheel._timer.isActive())
    assert bar.value() == 300
    send(area, -120)
    area.hide()
    assert not wheel._timer.isActive()


def test_system_phase_takes_over_without_extra_inertia(area, qtbot):
    bar = area.verticalScrollBar()
    send(area, -120)
    wheel = area._drifox_fast_wheel_filter
    pivot = bar.value()
    send(area, phase=Qt.ScrollBegin)
    assert not wheel._timer.isActive()
    for phase, pixels in [(Qt.ScrollUpdate, -3), (Qt.ScrollMomentum, -2), (Qt.ScrollMomentum, -1)]:
        qtbot.wait(8)
        send(area, angle=-120, pixel=pixels, phase=phase)
        pivot -= pixels
        assert bar.value() == pivot
    send(area, -120, phase=Qt.ScrollMomentum)
    send(area, phase=Qt.ScrollEnd)
    qtbot.wait(190)
    assert bar.value() == pivot + 60 and not wheel._timer.isActive()
    send(area, horizontal=-120)
    assert area.horizontalScrollBar().value() > 0 and not wheel._timer.isActive()
    for modifier in (Qt.ControlModifier, Qt.MetaModifier):
        send(area, -120, modifiers=modifier)
        assert not wheel._timer.isActive()


def test_nested_handoff_and_outer_bounce(area, qtbot):
    outer = area.verticalScrollBar()
    outer.setValue(0)
    inner = _area(area.widget())
    child = inner.verticalScrollBar()
    child.setValue(child.maximum())
    send(inner, -120)
    assert 0 < outer.value() < 90
    qtbot.wait(16)
    pivot = outer.value()
    send(inner, 120)
    assert not area._drifox_fast_wheel_filter._timer.isActive()
    qtbot.waitUntil(lambda: child.value() == child.maximum() - 90)
    assert outer.value() == pivot
    outer.setValue(0)
    child.setValue(0)
    send(inner, 120)
    qtbot.waitUntil(lambda: area.widget().y() > 0)
    assert inner.widget().y() == 0
    qtbot.waitUntil(lambda: area.widget().y() == 0)
    assert outer.value() == 0


def test_separate_window_never_hands_off(area, qtbot):
    dialog = QWidget(area, Qt.Window)
    dialog.resize(400, 300)
    child = _area(dialog)
    dialog.show()
    qtbot.waitExposed(dialog)
    send(child, pixel=14, phase=Qt.ScrollUpdate)
    assert child.widget().y() > 0
    assert area.verticalScrollBar().value() == 800


def test_explicit_zero_and_motion_preference(area, qtbot, monkeypatch):
    install_fast_wheel(area, smooth_ms=0, native_scrollbar=False)
    send(area, -120)
    assert area.verticalScrollBar().value() == 890
    assert area._drifox_fast_wheel_filter._timer is None
    other = _area()
    qtbot.addWidget(other)
    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: False))
    send(other, -120)
    assert other.verticalScrollBar().value() == 90
    assert other._drifox_fast_wheel_filter._timer is None


def test_line_units_and_heavy_view_policy(qtbot):
    plain = QPlainTextEdit("line\n" * 200)
    table = QTableWidget(200, 2)
    for widget in (plain, table):
        qtbot.addWidget(widget)
        widget.show()
        install_fast_wheel(widget, native_scrollbar=False)
        assert widget._drifox_fast_wheel_filter._smooth_ms == 0
    height = plain.fontMetrics().lineSpacing()
    send(plain, pixel=1 - height, phase=Qt.ScrollUpdate)
    assert plain.verticalScrollBar().value() == 0
    send(plain, pixel=-1, phase=Qt.ScrollUpdate)
    assert plain.verticalScrollBar().value() == 1


def test_reversal_before_bounce_paint(area, qtbot):
    bar = area.verticalScrollBar()
    bar.setValue(0)
    send(area, 120)
    elastic = area._drifox_fast_wheel_filter._elastic
    assert elastic._frame.isActive()
    send(area, -120)
    assert not elastic._frame.isActive()
    qtbot.waitUntil(lambda: bar.value() == 90)
    assert area.widget().y() == -90


def test_reduce_motion_mid_scroll(area, monkeypatch, qtbot):
    send(area, -120)
    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: False))
    qtbot.waitUntil(lambda: not area._drifox_fast_wheel_filter._timer.isActive())
    assert area.verticalScrollBar().value() == 890
