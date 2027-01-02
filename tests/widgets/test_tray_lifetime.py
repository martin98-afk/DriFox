"""只使用托盘和窗口替身，禁止创建桌面图标或注册系统快捷键。"""

import weakref
from unittest.mock import Mock

import pytest
from PyQt5 import sip
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend import tray_manager
from plugins.qt_frontend.tray_manager import TrayManager


def _window(*, visible=True, minimized=False):
    obj = Mock()
    obj.window.return_value = obj
    obj.isMinimized.return_value = minimized
    obj.isHidden.return_value = not visible
    obj.isVisible.return_value = visible
    return obj


@pytest.fixture
def tray(qapp, monkeypatch):
    monkeypatch.setattr(TrayManager, "_instance", None)
    monkeypatch.setattr(tray_manager, "QSystemTrayIcon", Mock())
    monkeypatch.setattr(TrayManager, "_build_context_menu", Mock())
    item = TrayManager()
    item._tab_manager_window = _window()
    yield item
    item.deleteLater()


def test_completed_notification_does_not_retain_closed_window(tray):
    target = QWidget()
    ref = weakref.ref(target)
    tray.notify("完成", "结果", target, session_id="original")
    tray._tray_icon.showMessage.assert_called_once()
    del target
    assert ref() is None
    tray._on_message_clicked()
    tray._tab_manager_window.activateWindow.assert_called_once()
    tray._tab_manager_window._bind_session.assert_called_once_with("original")


def test_click_after_native_deletion_can_restore_a_different_window(tray):
    target = QWidget()
    tray.notify("完成", "结果", target, session_id="original")
    sip.delete(target)
    tray._on_message_clicked()
    tray._tab_manager_window.activateWindow.assert_called_once()
    tray._tab_manager_window._bind_session.assert_called_once_with("original")


def test_notification_click_restores_latest_target_and_replaces_previous_session(tray):
    first, second = _window(), _window(minimized=True)
    tray.notify("完成", "一", first, session_id="one")
    tray.notify("完成", "二", second, session_id="two")
    tray._on_message_clicked()
    first.activateWindow.assert_not_called()
    second.showNormal.assert_called_once()
    second.activateWindow.assert_called_once()
    tray._tab_manager_window._bind_session.assert_called_once_with("two")


@pytest.mark.parametrize("entry", ["_show_main_window", "_toggle_all_windows", "_on_tray_activated"])
def test_visible_but_minimized_main_window_is_restored(tray, entry):
    main = tray._tab_manager_window = _window(minimized=True)
    if entry == "_on_tray_activated":
        tray._on_tray_activated(tray_manager.QSystemTrayIcon.Trigger)
    else:
        getattr(tray, entry)()
    main.showNormal.assert_called_once()
    main.hide.assert_not_called()
    main.activateWindow.assert_called_once()


def test_toggle_hides_visible_window_and_debounces(tray):
    tray._toggle_all_windows()
    tray._toggle_all_windows()
    tray._tab_manager_window.hide.assert_called_once()


def test_unregister_deleted_qt_object_and_focus_other_registered_window(tray):
    tray._tab_manager_window = None
    target, other = QWidget(), _window(visible=False)
    tray.register_window(target)
    tray.register_window(other)
    tray.register_window(other)
    assert tray.window_count == 2
    sip.delete(target)
    tray.unregister_window(target)
    assert tray.window_count == 1
    tray.notify("更新", "请查看")
    tray._on_message_clicked()
    other.show.assert_called_once()
    other.activateWindow.assert_called_once()


def test_notification_during_cleanup_is_ignored(tray):
    tray._tray_icon = None
    tray.notify("关闭中", "这条消息不应再弹出")


@pytest.mark.parametrize("minimized", [False, True])
def test_mac_reopen_restores_hidden_or_minimized_main(tray, minimized, monkeypatch):
    main = tray._tab_manager_window = _window(visible=minimized, minimized=minimized)
    monkeypatch.setattr(tray_manager.QApplication, "activeWindow", lambda: None)
    tray._restore_on_mac_activation(Qt.ApplicationInactive)
    main.activateWindow.assert_not_called()
    tray._restore_on_mac_activation(Qt.ApplicationActive)
    (main.showNormal if minimized else main.show).assert_called_once()
    main.raise_.assert_called_once()
    main.activateWindow.assert_called_once()


def test_mac_activation_leaves_plugin_window_startup_and_shutdown_alone(tray, monkeypatch):
    main = tray._tab_manager_window = _window(visible=False)
    monkeypatch.setattr(tray_manager.QApplication, "activeWindow", lambda: _window())
    tray._restore_on_mac_activation(Qt.ApplicationActive)
    monkeypatch.setattr(tray_manager.QApplication, "activeWindow", lambda: None)
    main._first_window_ready = False
    tray._restore_on_mac_activation(Qt.ApplicationActive)
    main._first_window_ready = True
    tray._tray_icon.isVisible.return_value = False
    tray._restore_on_mac_activation(Qt.ApplicationActive)
    tray._remove_mac_monitor = remove = Mock()
    tray.cleanup()
    tray.cleanup()
    remove.assert_called_once()
    tray._restore_on_mac_activation(Qt.ApplicationActive)
    main.show.assert_not_called()
    main.activateWindow.assert_not_called()
