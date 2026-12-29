"""Servo 原生选择控件的 Qt 弹层布局与回执回归。"""

from PyQt5.QtCore import Qt, QPoint, QEvent
from PyQt5.QtGui import QMouseEvent
from PyQt5.QtWidgets import QApplication, QDialog, QListWidget, QPushButton, QWidget
from plugins.qt_frontend.widgets.servo_controls import page_dialog


def _select_event(options, *, multiple=False, selected=None):
    # Rust SelectElementOption.id is a usize index; `selected` holds selected option ids (integers).
    res_list = []
    for i, pair in enumerate(options):
        label, integer_id = pair if isinstance(pair, tuple) else (pair, i)
        assert isinstance(integer_id, int)
        res_list.append({"Option": {"label": label, "id": integer_id, "is_disabled": False}})
    if selected is None:
        selected = [0] if res_list and not multiple else []
    return {"kind": "select", "multiple": multiple, "selected": list(selected), "options": res_list}


def test_short_select_dialog_fits_options_and_returns_selection(qtbot):
    dialog, read = page_dialog(
        None,
        _select_event([("自动选择", 0), ("内置预算计算", 1), ("Codex 窗口预算", 2)], selected=[0]),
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
    assert read() == [1]


def test_anchored_select_popup_records_nonmodal_position(qtbot):
    parent = QWidget()
    parent.resize(400, 300)
    qtbot.addWidget(parent)
    parent.show()
    qtbot.waitUntil(parent.isVisible)

    event = _select_event([("A", 0), ("B", 1)])
    event["anchor"] = [40.0, 60.0, 120.0, 30.0]
    dialog, _ = page_dialog(parent, event)
    qtbot.addWidget(dialog)
    assert dialog.windowFlags() & Qt.Popup
    assert dialog.property("_servo_select_popup") is True
    pos = getattr(dialog, "_servo_popup_pos", None)
    assert isinstance(pos, tuple) and len(pos) == 2


def _bare_servo_view(qtbot):
    """最小宿主桩：只提供 _show_control / _hide_control / _SelectPopupFilter 读取的属性，不走 Servo 渲染管线。"""
    from plugins.qt_frontend.widgets.servo_view import ServoView

    class _HostStub(QWidget):
        def __init__(self):
            super().__init__()
            self._closed = True
            self._dialogs = {}
            self._ime = None
            self._paint_y = 0
            self._hold_input_method = False
            self._composing = False
            self.sent = []

        def _send(self, command, **fields):
            self.sent.append((command, fields))

        def _show_control(self, event):
            return ServoView._show_control(self, event)

        def _hide_control(self, key):
            return ServoView._hide_control(self, key)

    view = _HostStub()
    qtbot.addWidget(view)
    view.resize(800, 600)
    view.show()
    qtbot.waitUntil(view.isVisible)
    return view, view.sent


def test_anchored_select_opens_nonmodal_menu_and_reports_pick(qtbot):
    view, sent = _bare_servo_view(qtbot)

    opened_modally = []
    orig_dialog_open = QDialog.open

    def guard_open(self):
        opened_modally.append(self)
        return orig_dialog_open(self)

    QDialog.open = guard_open
    try:
        event = _select_event([("自动选择", 0), ("内置预算计算", 1)], selected=[0])
        event["id"] = 7
        event["rect"] = [20, 40, 200, 30]
        view._show_control(event)
    finally:
        QDialog.open = orig_dialog_open

    assert opened_modally == [], "anchored single-select must NOT call QDialog.open() (turns into Sheet on macOS)"
    assert list(view._dialogs) == [7]
    dialog = view._dialogs[7]
    assert int(dialog.windowFlags()) & Qt.Popup
    assert dialog.windowModality() == Qt.NonModal

    choices = dialog.findChild(QListWidget, "servoSelectChoices")
    qtbot.mouseClick(choices.viewport(), Qt.LeftButton, pos=choices.visualItemRect(choices.item(1)).center())
    qtbot.waitUntil(lambda: 7 not in view._dialogs)

    assert sent[0][0] == "control_reply"
    assert sent[0][1] == {"key": 7, "value": [1]}


def test_outside_click_dismisses_select_popup_and_clears_open_state(qtbot):
    view, sent = _bare_servo_view(qtbot)
    event = _select_event([("合并", 0), ("顺序", 1)], selected=[0])
    event["id"] = 9
    event["rect"] = [20, 40, 120, 30]
    view._show_control(event)
    assert 9 in view._dialogs

    outside_global = view.mapToGlobal(QPoint(600, 500))
    press = QMouseEvent(
        QEvent.MouseButtonPress,
        view.mapFromGlobal(outside_global),
        outside_global,
        Qt.LeftButton,
        Qt.LeftButton,
        Qt.NoModifier,
    )
    QApplication.instance().sendEvent(view, press)
    qtbot.waitUntil(lambda: 9 not in view._dialogs)

    # Must reply with current selection rather than None, so Rust calls select.submit() and exits :open.
    assert sent[0][0] == "control_reply"
    assert sent[0][1]["key"] == 9
    assert sent[0][1]["value"] == [0]


def test_anchored_multi_select_never_blocks_the_window(qtbot):
    view, sent = _bare_servo_view(qtbot)
    event = _select_event(["甲", "乙"], multiple=True, selected=[0])
    view._show_control(dict(event, id=1, anchor=[10, 10, 120, 24]))
    dialog = view._dialogs[1]
    assert QApplication.activeModalWidget() is None
    assert QApplication.activePopupWidget() is dialog
    choices = dialog.findChild(QListWidget)
    choices.item(1).setSelected(True)
    qtbot.mouseClick(dialog.findChild(QPushButton, "servoSelectAccept"), Qt.LeftButton)
    assert sent[0] == ("control_reply", {"key": 1, "value": [0, 1]})


def test_select_replacement_does_not_leave_an_old_popup_or_double_reply(qtbot):
    view, sent = _bare_servo_view(qtbot)
    event = dict(_select_event(["甲", "乙"]), id=1, anchor=[10, 10, 120, 24])
    view._show_control(event)
    first = view._dialogs[1]
    view._show_control(dict(event, id=2))
    assert not first.isVisible()
    assert sent[0] == ("control_reply", {"key": 1, "value": [0]})
    second = view._dialogs[2]
    view._show_control(dict(event, id=2))
    assert not second.isVisible()
    view._dialogs[2].reject()
    assert [data["key"] for cmd, data in sent if cmd == "control_reply"] == [1, 2]
    assert QApplication.activePopupWidget() is None


def test_reloading_document_releases_only_its_dialog_and_restores_window_clicks(qtbot):
    from PyQt5.QtTest import QTest

    from plugins.qt_frontend.widgets.servo_view import ServoView

    window = QWidget()
    qtbot.addWidget(window)
    window.resize(640, 400)
    view = ServoView(window)
    view.setGeometry(160, 0, 480, 300)
    sidebar = QPushButton("侧栏", window)
    sidebar.move(10, 10)
    window.show()
    qtbot.waitUntil(view.isVisible)
    clicks = []
    sidebar.clicked.connect(lambda: clicks.append(True))

    # 无锚点的选择框仍是合法的模态对话框。文档换代后，旧框不能继续阻塞窗口。
    view._show_control(dict(_select_event(["甲", "乙"], multiple=True), id=1))
    assert QApplication.activeModalWidget() is view._dialogs[1]
    pos = sidebar.mapTo(window, sidebar.rect().center())
    QTest.mouseClick(window.windowHandle(), Qt.LeftButton, pos=pos)
    assert not clicks
    other = ServoView(window)
    other._dispatch({"event": "load_started"})
    assert QApplication.activeModalWidget() is view._dialogs[1]
    view._dispatch({"event": "load_started"})
    assert not view._dialogs and QApplication.activeModalWidget() is None
    QTest.mouseClick(window.windowHandle(), Qt.LeftButton, pos=pos)
    assert clicks == [True]

    view._show_control(dict(_select_event(["甲", "乙"]), id=2, anchor=[15, 20, 100, 24]))
    assert QApplication.activePopupWidget() is view._dialogs[2]
    view.hide()
    assert not view._dialogs and QApplication.activePopupWidget() is None
    QTest.mouseClick(window.windowHandle(), Qt.LeftButton, pos=pos)
    assert clicks == [True, True]


def test_long_select_dialog_caps_list_and_keeps_scrolling(qtbot):
    options = [(f"选项 {index:03}", index) for index in range(100)]
    dialog, _ = page_dialog(None, _select_event(options))
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(dialog.isVisible)

    choices = dialog.findChild(QListWidget, "servoSelectChoices")
    assert choices is not None
    assert choices.height() <= 480
    assert choices.verticalScrollBar().maximum() > 0
