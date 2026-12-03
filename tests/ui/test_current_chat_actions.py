"""当前会话标题栏的归档、永久删除及取消确认。"""

from pathlib import Path

import pytest
from PyQt5.QtCore import QPoint, QRect, QTimer, Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QMenu, QPushButton

from app.widgets.common_dialogs import ConfirmDialog


@pytest.mark.ui
@pytest.mark.parametrize("action,confirm", [("归档", None), ("删除", "取消"), ("删除", "删除")])
def test_remove_current_chat(ui_session, qtbot, action, confirm):
    window = ui_session
    history = window.history_manager
    session = window.session_manager.get_current_session()
    sid = session.session_id
    session.set_messages([{"role": "user", "content": "菜单测试消息"}])
    history.save_session(messages=session.messages, session_id=sid, title="菜单测试")
    history.flush()
    assert history.get_pin_state(sid) is False

    def answer_dialog():
        dialog = next(d for d in window.window().findChildren(ConfirmDialog) if d.isVisible())
        button = next(b for b in dialog.findChildren(QPushButton) if b.text() == confirm)
        button.click()

    def select_action():
        menu = QApplication.activePopupWidget()
        assert isinstance(menu, QMenu)
        item = next(a for a in menu.actions() if a.text() == action)
        assert item.isEnabled()
        if confirm:
            QTimer.singleShot(100, answer_dialog)
        QTest.mouseClick(menu, Qt.LeftButton, pos=menu.actionGeometry(item).center())

    QTimer.singleShot(0, select_action)
    window._share_btn.click()
    history.flush()
    kept = confirm == "取消"
    assert (window.session_manager.get_current_session().session_id == sid) == kept
    assert (history.get_session_by_session_id(sid) is not None) == kept
    assert any(item["session_id"] == sid for item in history.get_archived_sessions()) == (action == "归档")


@pytest.mark.ui
def test_session_title_and_menu_follow_workbench_toggle(ui_session, ui_app, qtbot, monkeypatch):
    from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

    tm, chat = ui_app["tm"], ui_session
    reg = UIPluginRegistry.get_instance()
    plugins = Path(__file__).resolve().parents[2] / "plugins"
    assert reg.ensure_plugin_loaded("file-tree", plugins / "file-tree")
    tm.resize(1400, 720)
    tm.set_workbench_visible(False, animate=False)
    button = chat._share_btn
    toggle = tm.titleBar._workbench_btn
    actions = []
    monkeypatch.setattr(QMenu, "exec_", lambda menu, pos: actions.extend(a.text() for a in menu.actions()))
    for expanded in (True, False):
        qtbot.mouseClick(toggle, Qt.LeftButton)
        qtbot.waitUntil(
            lambda: tm.is_workbench_visible() == expanded
            and (tm._wb_anim is None or tm._wb_anim.state() == tm._wb_anim.Stopped)
        )
        assert tm.workbench_panel.isVisible() == expanded
        title = chat.title_edit
        assert title.isVisible()
        title_rect = QRect(title.mapToGlobal(QPoint()), title.size())
        viewport = chat.chat_scroll_area.viewport()
        if tm.titleBar._is_mac:
            assert tm.titleBar.isAncestorOf(title)
            assert chat._session_bar.title_row.parentWidget() is tm.titleBar.session_slot
            assert chat._session_bar.message_overlap == 0
            assert viewport.mapToGlobal(QPoint()).y() > title_rect.bottom()
            for control in (toggle, button, tm.titleBar._sidebar_btn):
                for point in (control.rect().center(), control.rect().topLeft() + QPoint(2, 2)):
                    assert tm.childAt(control.mapTo(tm, point)) is control
            assert abs(button.mapTo(tm, button.rect().center()).y() - toggle.mapTo(tm, toggle.rect().center()).y()) <= 1
        else:
            surface = chat._session_bar.surface
            assert surface.geometry().contains(title_rect.center())
            assert viewport.mapFromGlobal(title_rect.center()).y() >= 0
            assert chat._session_bar.message_overlap >= title.height() // 2
            assert surface.mask().isEmpty() or surface.mask().contains(surface.mapFromGlobal(title_rect.center()))
            assert tm._chat_frame.rect().contains(tm._chat_frame.mapFromGlobal(title_rect.center()))
        assert button.parentWidget() is chat._session_bar.title_row
        menu_right = button.mapToGlobal(button.rect().topRight()).x()
        assert 0 <= chat._session_bar.title_row.width() - button.geometry().right() - 1 <= 8
        assert menu_right < toggle.mapToGlobal(QPoint()).x()
        if expanded and not tm.titleBar._is_mac:
            assert menu_right < tm._workbench_frame.mapToGlobal(QPoint()).x()
        if expanded:
            assert tm.open_workbench_tab("file-tree")
            assert tm.workbench_panel.current_tab_id() == "file-tree"
            assert tm.workbench_panel.mapToGlobal(QPoint()).y() > toggle.mapToGlobal(toggle.rect().bottomLeft()).y()
        actions.clear()
        qtbot.mouseClick(button, Qt.LeftButton)
        assert "重命名会话" in actions and "分享对话" in actions


@pytest.mark.ui
def test_drag_from_across_top_row(ui_session, ui_app, qtbot, monkeypatch):
    from PyQt5.QtCore import QEvent, QPointF
    from PyQt5.QtGui import QMouseEvent

    tm, chat = ui_app["tm"], ui_session
    bar = tm.titleBar
    tm.resize(1400, 720)
    moves = []
    monkeypatch.setattr(bar, "_start_system_move", moves.append)

    def drag(target, point):
        moves.clear()
        qtbot.mousePress(target, Qt.LeftButton, pos=point)
        end = point + QPoint(QApplication.startDragDistance() + 2, 0)
        move = QMouseEvent(
            QEvent.MouseMove, QPointF(end), QPointF(target.mapToGlobal(end)), Qt.NoButton, Qt.LeftButton, Qt.NoModifier
        )
        QApplication.sendEvent(target, move)
        qtbot.mouseRelease(target, Qt.LeftButton, pos=end)

    def drag_background(x):
        point = QPoint(x, bar.height() // 2)
        target = tm.childAt(point) or tm
        drag(target, target.mapFromGlobal(tm.mapToGlobal(point)))
        assert len(moves) == 1, (x, target)

    for expanded in (True, False):
        tm.set_workbench_visible(expanded, animate=False)
        qtbot.waitUntil(lambda: chat.title_edit._label.isVisible() and tm.workbench_panel.isVisible() == expanded)
        # 取样点避开标题栏左侧折叠钮（mac 上按钮在交通灯右侧）
        drag_background(tm._tab_panel.width() + 120)
        label = chat.title_edit._label
        drag(label, label.rect().center())
        assert len(moves) == 1
        drag_background(tm.mapFromGlobal(bar._workbench_btn.mapToGlobal(QPoint())).x() - 40)
        if expanded:
            drag_background(tm._workbench_frame.mapTo(tm, QPoint()).x() + 30)

    editor = chat.title_edit._edit
    qtbot.mouseClick(label, Qt.LeftButton)
    assert editor.isHidden()
    qtbot.mouseDClick(label, Qt.LeftButton)
    qtbot.waitUntil(tm.isMaximized)
    assert editor.isHidden()
    qtbot.mouseDClick(label, Qt.LeftButton)
    qtbot.waitUntil(lambda: not tm.isMaximized())
    assert editor.isHidden()

    def select_rename():
        menu = QApplication.activePopupWidget()
        action = next(action for action in menu.actions() if action.text() == "重命名会话")
        qtbot.mouseClick(menu, Qt.LeftButton, pos=menu.actionGeometry(action).center())

    QTimer.singleShot(0, select_rename)
    chat._share_btn.click()
    qtbot.waitUntil(editor.hasFocus)
    assert editor.selectedText() == chat.title_edit.text()
    drag(editor, editor.rect().center())
    assert not moves
    editor.selectAll()
    QTest.keyClicks(editor, "Renamed session")
    qtbot.keyClick(editor, Qt.Key_Return)
    assert editor.isHidden()
    assert chat.session_manager.get_current_session().topic_summary == "Renamed session"
    toggle = bar._sidebar_btn
    drag(toggle, toggle.rect().center())
    assert not moves


@pytest.mark.ui
def test_title_gradient_continues_under_window_controls(ui_app, ui_session, qtbot, monkeypatch):
    from PyQt5.QtGui import QColor, QGradient, QLinearGradient

    tm = ui_app["tm"]
    bar = tm.titleBar
    tm.set_workbench_visible(False, animate=False)
    if bar._is_mac:
        pytest.skip("macOS 主窗口使用独立标题行")
    old_size = tm.size()
    try:
        tm.resize(960, 640)
        backdrop = ui_session._session_bar._backdrop
        qtbot.waitUntil(backdrop.isVisible)
        fade = QLinearGradient(0, 0, 0, 1)
        fade.setCoordinateMode(QGradient.ObjectBoundingMode)
        fade.setColorAt(0, QColor("#ed4382"))
        fade.setColorAt(1, QColor("#3243ce"))
        monkeypatch.setattr(backdrop, "_fade", fade)

        # 每次 resize 同步返回后立即取原生渐变层，覆盖旧按钮位置和新边界两侧。
        for width in (990, 1040, 1120):
            wc = getattr(bar, "window_controls", None)
            edge = wc if wc is not None else bar
            previous_edge = edge.mapToGlobal(QPoint(2, 10))
            tm.resize(width, tm.height())
            assert previous_edge.x() < edge.mapToGlobal(QPoint()).x()
            image = backdrop.grab().toImage()
            scale = backdrop.devicePixelRatioF()
            for point in (previous_edge, edge.mapToGlobal(QPoint(-2, 10)), edge.mapToGlobal(QPoint(2, 10))):
                local = backdrop.mapFromGlobal(point)
                assert backdrop.rect().contains(local)
                assert backdrop.mask().isEmpty() or backdrop.mask().contains(local)
                color = image.pixelColor(round(local.x() * scale), round(local.y() * scale))
                assert abs(color.green() - 67) <= 4 and color.alpha() == 255
    finally:
        tm.resize(old_size)


@pytest.mark.ui
def test_window_controls_follow_live_resize_before_idle(ui_app, ui_session, qtbot, monkeypatch):
    import sys
    if sys.platform != "win32":
        pytest.skip("检查 Windows 分层窗口实际呈现的位置")
    import win32gui

    tm = ui_app["tm"]
    header = ui_session._session_bar
    old_size = tm.size()
    scans = []
    sync = header._sync_layer_masks

    def count_scans(*args):
        scans.append(1)
        return sync(*args)

    monkeypatch.setattr(header, "_sync_layer_masks", count_scans)
    try:
        tm.resize(920, 640)
        qtbot.waitUntil(lambda: not tm._resize_blocking)
        for width in range(948, 1280, 28):
            scans.clear()
            tm.resize(width, 640)
            # 不等待定时器、不 grab（grab 会强制补画），直接读取 Win32 可见窗口的边界。
            right = win32gui.GetWindowRect(int(tm.titleBar.window_controls.winId()))[2]
            owner_right = win32gui.GetClientRect(int(tm.winId()))[2]
            owner_right = win32gui.ClientToScreen(int(tm.winId()), (owner_right, 0))[0]
            assert abs(right - owner_right) <= 1, (width, right, owner_right)
            assert len(scans) <= 1, (width, len(scans))
    finally:
        tm.resize(old_size)


@pytest.mark.ui
def test_session_title_follows_native_resize_before_qt_idle(ui_app, ui_session, qtbot):
    import ctypes
    import sys

    if sys.platform != "win32":
        pytest.skip("检查 Windows 原生缩放消息下的会话标题")
    import win32gui
    from ctypes.wintypes import RECT

    tm = ui_app["tm"]
    header = ui_session._session_bar
    hwnd = int(tm.winId())
    qtbot.waitUntil(lambda: header._backdrop.isVisible())
    current = RECT()
    assert ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(current))
    base = (current.left, current.top, current.right, current.bottom)
    base_width = header._backdrop.width()
    button = ui_session._share_btn
    base_button_right = button.mapToGlobal(button.rect().topRight()).x()
    scale = tm.devicePixelRatioF()
    tm._native_resize_anchor = None
    win32gui.SendMessage(hwnd, tm._WM_ENTERSIZEMOVE, 0, 0)
    try:
        for delta in (24, 56, 56):
            target = RECT(base[0], base[1], base[2] + delta, base[3])
            win32gui.SendMessage(hwnd, tm._WM_SIZING, 2, ctypes.addressof(target))
            expected = round(delta / scale)
            assert abs(header._backdrop.width() - base_width - expected) <= 1
            button_right = button.mapToGlobal(button.rect().topRight()).x()
            assert abs(button_right - base_button_right - expected) <= 1
            assert win32gui.IsWindow(int(header._backdrop.winId()))
    finally:
        win32gui.SendMessage(hwnd, tm._WM_EXITSIZEMOVE, 0, 0)


@pytest.mark.ui
def test_window_buttons_receive_native_hits_at_edges(ui_app, ui_session, qtbot):
    if QApplication.platformName() != "windows":
        pytest.skip("检查 Windows 透明窗口的逐像素命中")
    import win32con
    import win32gui

    tm = ui_app["tm"]
    bar = tm.titleBar
    group = bar.window_controls
    # WindowFromPoint 读取整个桌面的 z 序，采样期间将测试浮层置顶。
    hwnd = int(group.winId())
    flags = win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE
    was_topmost = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE) & win32con.WS_EX_TOPMOST
    original = tm.pos()
    screen = tm.screen().availableGeometry()
    try:
        tm.move(screen.center().x() - tm.width() + group.width(), screen.center().y())
        tm.raise_()
        qtbot.waitExposed(group)
        group.raise_()
        group.repaint()
        win32gui.SetWindowPos(hwnd, win32con.HWND_TOPMOST, 0, 0, 0, 0, flags)
        scale = group.devicePixelRatioF()
        for button in (bar._workbench_btn, bar.minBtn, bar.maxBtn, bar.closeBtn):
            rect = button.rect().adjusted(1, 1, -1, -1)
            for point in (rect.topLeft(), rect.bottomRight(), rect.bottomLeft(), rect.topRight()):
                local = button.mapTo(group, point)
                native = win32gui.ClientToScreen(hwnd, (round(local.x() * scale), round(local.y() * scale)))
                hit = win32gui.WindowFromPoint(native)
                assert hit == hwnd, (button, point, win32gui.GetClassName(hit),
                                     group.grab().toImage().pixelColor(round(local.x()*scale), round(local.y()*scale)).alpha(),
                                     group.mask().contains(local), group.mask().isEmpty(), win32gui.GetWindowRect(hwnd))
                assert group.childAt(local) is button
    finally:
        if not was_topmost:
            win32gui.SetWindowPos(hwnd, win32con.HWND_NOTOPMOST, 0, 0, 0, 0, flags)
        tm.move(original)
