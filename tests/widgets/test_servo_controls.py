"""Servo 原生选择控件的 Qt 弹层布局与回执回归。"""

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QListWidget, QPushButton

from plugins.qt_frontend.widgets.servo_controls import page_dialog


def _select_event(options, *, multiple=False, selected=None):
    return {
        "kind": "select",
        "multiple": multiple,
        "selected": selected or [],
        "options": [{"Option": {"label": label, "id": value, "is_disabled": False}} for value, label in options],
    }


def test_short_select_dialog_fits_options_and_returns_selection(qtbot):
    dialog, read = page_dialog(
        None, _select_event([("auto", "自动选择"), ("budget", "内置预算计算"), ("codex", "Codex 窗口预算")])
    )
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(dialog.isVisible)

    choices = dialog.findChild(QListWidget, "servoSelectChoices")
    cancel = dialog.findChild(QPushButton, "servoSelectCancel")
    accept = dialog.findChild(QPushButton, "servoSelectAccept")
    assert choices is not None
    assert choices.count() == 3
    assert dialog.height() < 260
    assert cancel is not None and cancel.text() == "取消"
    assert accept is not None and accept.text() == "确定"

    choices.setCurrentRow(1)
    qtbot.mouseClick(accept, Qt.LeftButton)
    assert read() == ["budget"]


def test_anchored_select_popup_records_position_for_open(qtbot):
    from PyQt5.QtWidgets import QWidget

    parent = QWidget()
    parent.resize(400, 300)
    qtbot.addWidget(parent)
    parent.show()
    qtbot.waitUntil(parent.isVisible)

    event = _select_event([("a", "A"), ("b", "B")])
    event["anchor"] = [40.0, 60.0, 120.0, 30.0]
    dialog, _ = page_dialog(parent, event)
    qtbot.addWidget(dialog)
    assert dialog.windowFlags() & Qt.Popup
    pos = getattr(dialog, "_servo_popup_pos", None)
    assert isinstance(pos, tuple) and len(pos) == 2


def test_long_select_dialog_caps_list_and_keeps_scrolling(qtbot):
    options = [(str(index), f"选项 {index:03}") for index in range(100)]
    dialog, _ = page_dialog(None, _select_event(options))
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(dialog.isVisible)

    choices = dialog.findChild(QListWidget, "servoSelectChoices")
    assert choices is not None
    assert choices.height() <= 480
    assert choices.verticalScrollBar().maximum() > 0
