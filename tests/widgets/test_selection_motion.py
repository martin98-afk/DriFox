"""原生选择控件的中间帧、点击语义和静止状态。"""

import pytest
from PyQt5.QtCore import QSignalBlocker, Qt
from PyQt5.QtWidgets import QVBoxLayout, QWidget

from plugins.qt_frontend.qt.controls import CheckBox, IndeterminateProgressRing, RadioButton
from plugins.qt_frontend.utils.design_tokens import Animations


@pytest.mark.parametrize("kind", [CheckBox, RadioButton])
def test_choice_motion_reverses_without_relayout(kind, qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    host = QWidget()
    qtbot.addWidget(host)
    column = QVBoxLayout(host)
    first, other = kind("第一项"), kind("第二项")
    column.addWidget(first)
    column.addWidget(other)
    first.setChecked(True)
    host.show()
    assert first._selection.animation is None
    original = other.geometry()
    other.setFocus()
    qtbot.keyClick(other, Qt.Key_Space)
    assert other.isChecked()
    anim = other._selection.animation
    anim.setCurrentTime(35)
    progress = other._selection.progress
    assert 0 < progress < 1
    mid = other.grab().toImage()
    if kind is RadioButton:
        first.click()
    else:
        other.click()
    assert not other.isChecked() and other._selection.progress == progress
    anim.setCurrentTime(anim.duration())
    assert other._selection.progress == 0 and other.geometry() == original
    assert mid != other.grab().toImage()
    other.click()
    host.hide()
    assert other._selection.progress == 1 and not anim.state()


def test_mixed_selection_and_blocked_update(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    box = CheckBox("全选")
    qtbot.addWidget(box)
    box.show()
    box.setCheckState(Qt.PartiallyChecked)
    partial = box.grab().toImage()
    box.setCheckState(Qt.Checked)
    assert partial != box.grab().toImage()
    assert box._selection.animation is None
    with QSignalBlocker(box):
        box.setChecked(False)
    box.grab()
    assert box._selection.progress == 0


def test_progress_ring_uses_no_clock_when_static(qtbot, monkeypatch):
    ring = IndeterminateProgressRing()
    qtbot.addWidget(ring)
    ring.resize(36, 36)
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    ring.show()
    assert not ring._timer.isActive() and not ring.grab().isNull()
    ring.hide()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    ring.show()
    assert ring._timer.isActive()
    ring.hide()
    assert not ring._timer.isActive()


def test_parent_collected_with_active_choice(qapp):
    import gc
    from weakref import ref

    parent = QWidget()
    parent.cycle = parent
    box = CheckBox("选项", parent)
    parent.show()
    box.click()
    handle = ref(box)
    del box, parent
    gc.collect()
    assert handle() is None
