"""输入框焦点反馈不改变文字、选区和尺寸，快速切换从当前帧续接。"""

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QVBoxLayout, QWidget

from plugins.qt_frontend.qt.controls import LineEdit, PasswordLineEdit, SearchLineEdit
from plugins.qt_frontend.utils.design_tokens import Animations


@pytest.mark.parametrize("kind", [LineEdit, SearchLineEdit, PasswordLineEdit])
def test_focus_underline_reverses(qapp, qtbot, monkeypatch, kind):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    host = QWidget()
    qtbot.addWidget(host)
    column = QVBoxLayout(host)
    first, second = LineEdit(), kind()
    column.addWidget(first)
    column.addWidget(second)
    host.resize(320, 100)
    host.show()
    first.setFocus()
    qapp.processEvents()
    second.setText("示例资料")
    original = second.geometry()
    sheet = second.styleSheet()
    second.setFocus(Qt.TabFocusReason)
    motion = second._focus_motion
    assert motion is not None and motion.state()
    motion.setCurrentTime(31)
    progress = second._focus_level
    assert 0 < progress < 1
    image = second.grab().toImage()
    y = image.height() - 1
    assert image.pixelColor(20, y) != image.pixelColor(image.width() // 2, y)
    first.setFocus(Qt.TabFocusReason)
    assert motion.startValue() == progress and motion.endValue() == 0
    assert second.styleSheet() == sheet and second.geometry() == original and second.text() == "示例资料"
    second.hide()
    assert not motion.state()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    second.show()
    qapp.processEvents()
    second.setFocus()
    assert not motion.state() and second._focus_level == 1
    first.setFocus()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    second.setStyleSheet("QLineEdit {border: none;}")
    second.setFocus()
    assert not motion.state()
