"""退出先撤下全部界面，保留实例直至会话保存完成。"""

from types import SimpleNamespace
from unittest.mock import Mock

from PyQt5.QtWidgets import QWidget


def test_exit_hides_visible_windows_before_cleanup(qapp, monkeypatch):
    from plugins.qt_frontend.tray_manager import TrayManager

    closed = []

    class Window(QWidget):
        def closeEvent(self, event):
            closed.append(self)
            super().closeEvent(event)

    windows = (Window(), Window())
    icon = Mock()
    monkeypatch.setattr(TrayManager, "_instance", SimpleNamespace(_tray_icon=icon))
    for window in windows:
        window.show()
    assert all(w.isVisible() for w in windows)
    TrayManager.hide_for_exit()
    icon.hide.assert_called()
    assert not any(w.isVisible() for w in windows)
    assert not closed
    for window in windows:
        window.close()
    assert closed == list(windows)
