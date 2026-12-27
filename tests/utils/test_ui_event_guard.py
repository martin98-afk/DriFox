"""应用级事件只进入对应的处理器，避免所有控件为无关事件重复回到 Python。"""

from PyQt5.QtCore import QCoreApplication, QEvent, QObject, Qt
from PyQt5.QtGui import QKeyEvent
from PyQt5.QtWidgets import QLineEdit


def test_route_only_matching_events_and_propagate_result(qapp):
    from plugins.qt_frontend.utils.ui_event_guard import install_event_guard

    class Listener(QObject):
        def eventFilter(self, obj, event):
            calls.append(event.type())
            return event.type() == QEvent.User

    class Target(QObject):
        def event(self, event):
            delivered.append(event.type())
            return False

    calls, delivered = [], []
    target = Target()
    listener = Listener()
    install_event_guard(target, QEvent.User, listener)
    install_event_guard(target, QEvent.User + 1, listener)
    install_event_guard(target, QEvent.User + 1, listener)
    calls.clear()
    delivered.clear()
    for kind in (QEvent.User, QEvent.User + 1, QEvent.User + 2):
        QCoreApplication.sendEvent(target, QEvent(kind))
    assert calls == [QEvent.User, QEvent.User + 1]
    assert delivered == [QEvent.User + 1, QEvent.User + 2]


def test_plain_typing_skips_text_selection(qtbot, monkeypatch):
    from plugins.qt_frontend.utils import mac_text_keys

    editor = QLineEdit()
    qtbot.addWidget(editor)
    reads = []
    monkeypatch.setattr(mac_text_keys, "_selection", lambda widget: reads.append(widget))
    guard = mac_text_keys.MacTextKeysGuard()
    for key in (Qt.Key_A, Qt.Key_K, Qt.Key_Enter, Qt.Key_Backspace, Qt.Key_Delete):
        assert not guard.eventFilter(editor, QKeyEvent(QEvent.KeyPress, key, Qt.NoModifier))
    assert not reads
