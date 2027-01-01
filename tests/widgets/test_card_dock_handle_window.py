"""独立窗口插件拖拽：按住插件拖拽按钮起拖时收起源窗口，取消或落空后恢复。"""
from PyQt5.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt5.QtGui import QKeyEvent, QMouseEvent
from PyQt5.QtWidgets import QApplication, QWidget
from plugins.qt_frontend.ui_plugin_registry import WindowInfo
from plugins.qt_frontend.widgets.cards.card_dock_handle import CardDockHandle
from plugins.qt_frontend.widgets.plugin_window import PluginWindow
from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow


class _Card(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.resize(320, 220)
        self.handle = CardDockHandle(self, title="独立窗口插件")


def _mouse(kind, target, global_pos, button, buttons):
    event = QMouseEvent(
        kind,
        QPointF(target.mapFromGlobal(global_pos)),
        QPointF(global_pos),
        button,
        buttons,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(target, event)


def _make_window(qtbot):
    info = WindowInfo("plug", "w1", _Card, title="独立窗口插件", width=360, height=280)
    win = PluginWindow(info)
    win.move(80, 80)
    win.show()
    qtbot.addWidget(win)
    qtbot.waitUntil(win.isVisible)
    return win, win.findChild(CardDockHandle)


def test_drag_grip_hides_standalone_window_until_cancel(qtbot, monkeypatch):
    host = QWidget()
    host.resize(900, 600)
    host.show()
    qtbot.addWidget(host)
    monkeypatch.setattr(TabManagerWindow, "get_instance", staticmethod(lambda: host))
    win, grip = _make_window(qtbot)
    start = grip.mapToGlobal(grip.rect().center())
    _mouse(QEvent.MouseButtonPress, grip, start, Qt.LeftButton, Qt.LeftButton)
    moved = start + QPoint(30, 30)
    _mouse(QEvent.MouseMove, grip, moved, Qt.NoButton, Qt.LeftButton)
    assert grip._preview is not None
    assert win.isHidden()
    QApplication.sendEvent(host, QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.KeyboardModifier.NoModifier))
    assert grip._start is None
    assert win.isVisible()


def test_drag_grip_restores_window_when_drop_changes_nothing(qtbot, monkeypatch):
    host = QWidget()
    host.resize(900, 600)
    host.show()
    qtbot.addWidget(host)
    monkeypatch.setattr(TabManagerWindow, "get_instance", staticmethod(lambda: host))
    win, grip = _make_window(qtbot)
    start = grip.mapToGlobal(grip.rect().center())
    _mouse(QEvent.MouseButtonPress, grip, start, Qt.LeftButton, Qt.LeftButton)
    _mouse(QEvent.MouseMove, grip, start + QPoint(30, 30), Qt.NoButton, Qt.LeftButton)
    assert win.isHidden()
    outside = host.frameGeometry().topLeft() - QPoint(40, 40)
    _mouse(QEvent.MouseButtonRelease, grip, outside, Qt.LeftButton, Qt.NoButton)
    qtbot.waitUntil(win.isVisible)
    assert grip._start is None
