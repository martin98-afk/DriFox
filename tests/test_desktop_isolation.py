"""离屏 Qt 仍可测试键鼠交互，macOS 的窗口服务器看不到测试窗口。"""

import os
import sys

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QLineEdit


def test_keyboard_and_mouse_stay_in_test_process(qapp, qtbot):
    assert qapp.platformName() == "offscreen"
    field = QLineEdit()
    qtbot.addWidget(field)
    field.show()
    field.activateWindow()
    qtbot.mouseClick(field, Qt.LeftButton)
    qtbot.keyClicks(field, "isolated")
    qapp.processEvents()
    assert field.text() == "isolated"

    if sys.platform == "darwin":
        from AppKit import NSWorkspace
        from Quartz import CGWindowListCopyWindowInfo, kCGNullWindowID, kCGWindowListOptionOnScreenOnly

        visible = CGWindowListCopyWindowInfo(kCGWindowListOptionOnScreenOnly, kCGNullWindowID)
        assert all(window["kCGWindowOwnerPID"] != os.getpid() for window in visible)
        assert NSWorkspace.sharedWorkspace().frontmostApplication().processIdentifier() != os.getpid()


def test_offscreen_message_box_preserves_explicit_choice(qapp, qtbot):
    from PyQt5.QtWidgets import QMessageBox

    assert qapp.platformName() == "offscreen"
    box = QMessageBox(QMessageBox.Question, "离屏测试", "继续？", QMessageBox.Ok | QMessageBox.Cancel)
    qtbot.addWidget(box)
    box.setDefaultButton(QMessageBox.Cancel)
    results = []
    box.finished.connect(results.append)
    box.open()
    assert box.isVisible() and not results
    cancel = box.button(QMessageBox.Cancel)
    assert cancel is not None and box.defaultButton() == cancel
    cancel.click()
    assert results == [QMessageBox.Cancel]
    assert box.clickedButton() == cancel
    assert not box.isVisible()
