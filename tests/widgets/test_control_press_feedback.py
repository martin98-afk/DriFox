"""通用控件的中间帧、隐藏和减少动态效果。"""

import sys

from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QFocusEvent
from PyQt5.QtTest import QSignalSpy, QTest

from plugins.qt_frontend.qt import ComboBox, SwitchButton
from plugins.qt_frontend.utils.motion import Animations


def test_combo_arrow_follows_popup_and_interrupts(qtbot, qapp, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    combo = ComboBox()
    qtbot.addWidget(combo)
    combo.addItems(["甲", "乙"])
    combo.resize(200, 36)
    combo.show()
    qapp.processEvents()
    combo.showPopup()
    try:
        motion = combo._arrow_motion
        assert motion and motion.state()
        motion.setCurrentTime(motion.duration() // 2)
        mid = combo._open_progress
        assert 0 < mid < 1 and not combo.grab().isNull()
        QTest.keyClick(combo.view(), Qt.Key_Escape)
        assert not combo.view().isVisible()
        assert combo._arrow_motion is motion and motion.startValue() == mid
        assert motion.endValue() == 0
        combo.hide()
        assert not motion.state() and combo._open_progress == 0
        monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
        combo.show()
        combo.showPopup()
        assert not motion.state() and combo._open_progress == 1
    finally:
        combo.hidePopup()
    assert combo._open_progress == 0


def test_switch_space_press_changes_ink_only_until_release(qapp, qtbot):
    toggle = SwitchButton("自动保存")
    qtbot.addWidget(toggle)
    toggle.show()
    toggle.setFocus(Qt.TabFocusReason)
    qapp.processEvents()
    events = QSignalSpy(toggle.checkedChanged)
    before = toggle.grab().toImage()
    label = toggle.label.geometry()
    assert toggle.focusPolicy() & Qt.TabFocus
    QTest.keyPress(toggle, Qt.Key_Space)
    assert toggle.isDown() and not toggle.isChecked() and len(events) == 0
    assert toggle.grab().toImage() != before
    QTest.keyRelease(toggle, Qt.Key_Space)
    assert toggle.isChecked() and len(events) == 1 and toggle.label.geometry() == label


def test_switch_focus_ring_only_for_keyboard_focus(qapp, qtbot, monkeypatch):
    """鼠标点出来的焦点不画虚线环，Tab 焦点照常显示。"""
    from plugins.qt_frontend.utils.design_tokens import Colors

    # 测试环境未加载主题，TEXT_PRIMARY 默认白字，焦点环在白底上看不见。
    monkeypatch.setattr(Colors, "TEXT_PRIMARY", "#112233")
    toggle = SwitchButton()
    qtbot.addWidget(toggle)
    toggle.show()
    qapp.processEvents()
    # 窗口激活会在事件循环里给首个可聚焦控件补焦点，清两次才拿到真正的无焦点画面。
    for _ in range(2):
        toggle.clearFocus()
        qapp.processEvents()
    assert not toggle.hasFocus()
    unfocused = toggle.grab().toImage()
    toggle.setFocus(Qt.TabFocusReason)
    qapp.processEvents()
    assert toggle.hasFocus() and toggle._keyboard_focus
    assert toggle.grab().toImage() != unfocused
    # 测试环境下窗口未必激活，平台会把 setFocus 的 reason 改成 ActiveWindowFocusReason，
    # 故直接投递鼠标焦点事件验证。
    toggle.focusInEvent(QFocusEvent(QEvent.FocusIn, Qt.MouseFocusReason))
    assert not toggle._keyboard_focus
    assert toggle.grab().toImage() == unfocused


def test_avatar_uses_installed_platform_font(qapp):
    from plugins.qt_frontend.utils.design_tokens import system_font_family
    from plugins.qt_frontend.widgets.cards.settings.personal_account_row import _avatar_metrics

    font, metrics = _avatar_metrics(32)
    assert font.family() == ("Segoe UI" if sys.platform == "win32" else system_font_family())
    assert metrics.inFont("M") and metrics.inFont("m")
