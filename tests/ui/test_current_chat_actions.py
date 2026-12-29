"""当前会话标题栏的归档、永久删除及取消确认。"""

from pathlib import Path

import pytest
from PyQt5.QtCore import QPoint, QRect, QTimer, Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QMenu, QPushButton

from plugins.qt_frontend.widgets.common_dialogs import ConfirmDialog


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
    window.title_edit._menu_btn.click()
    history.flush()
    if action == "归档":
        # 归档写盘/删库在后台线程，等完成回调回主线程后再断言
        qtbot.waitUntil(lambda: history.get_session_by_session_id(sid) is None, timeout=5000)
        qtbot.waitUntil(
            lambda: any(item["session_id"] == sid for item in history.get_archived_sessions()),
            timeout=5000,
        )
    kept = confirm == "取消"
    assert (window.session_manager.get_current_session().session_id == sid) == kept
    assert (history.get_session_by_session_id(sid) is not None) == kept
    assert any(item["session_id"] == sid for item in history.get_archived_sessions()) == (action == "归档")


@pytest.mark.ui
def test_session_title_and_menu_follow_workbench_toggle(ui_session, ui_app, qtbot, monkeypatch):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    tm, chat = ui_app["tm"], ui_session
    reg = UIPluginRegistry.get_instance()
    plugins = Path(__file__).resolve().parents[2] / "plugins"
    assert reg.ensure_plugin_loaded("file-tree", plugins / "file-tree")
    tm.resize(1400, 720)
    tm.set_workbench_visible(False, animate=False)
    button = chat.title_edit._menu_btn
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
        # 全高视口延伸到标题背后。校验首条消息的实际布局起点，避免正文被顶行遮挡。
        inset = chat.chat_layout.contentsMargins().top()
        assert inset == chat._session_bar.message_overlap > chat._session_bar.height()
        assert viewport.mapToGlobal(QPoint(0, inset)).y() > title_rect.bottom()
        if tm.titleBar._is_mac:
            assert chat._session_bar.isAncestorOf(title)
            assert chat._session_bar.title_row.parentWidget() is chat._session_bar
            for control in (toggle, button, tm.titleBar._sidebar_btn):
                for point in (control.rect().center(), control.rect().topLeft() + QPoint(2, 2)):
                    assert tm.childAt(control.mapTo(tm, point)) is control
            assert abs(button.mapTo(tm, button.rect().center()).y() - toggle.mapTo(tm, toggle.rect().center()).y()) <= 1
        else:
            header = chat._session_bar
            assert header.isAncestorOf(title)
            assert header.rect().contains(header.mapFromGlobal(title_rect.center()))
            assert tm._chat_frame.rect().contains(tm._chat_frame.mapFromGlobal(title_rect.center()))
        assert button.parentWidget() is chat.title_edit
        menu_right = button.mapToGlobal(button.rect().topRight()).x()
        # 右侧留白至少 4px；窗口按钮压在同一水平带时还会再让出按钮组宽度。
        assert chat._session_bar.title_row.width() - chat.title_edit.mapTo(
            chat._session_bar.title_row, button.rect().topRight()
        ).x() >= 4
        if tm.titleBar._is_mac:
            right_pad = chat._session_bar.title_row.layout().contentsMargins().right()
            assert right_pad == (0 if expanded else 42)
        if not tm.titleBar._is_mac:
            assert menu_right < toggle.mapToGlobal(QPoint()).x()
        if expanded and not tm.titleBar._is_mac:
            assert menu_right < tm._workbench_frame.mapToGlobal(QPoint()).x()
        if expanded:
            assert tm.open_workbench_tab("file-tree")
            assert tm.workbench_panel.current_tab_id() == "file-tree"
            # 工作台页签与窗口按钮共用顶行，标签和页面均不能挡到开关。
            panel = tm.workbench_panel
            toggle_bottom = toggle.mapToGlobal(toggle.rect().bottomLeft()).y()
            qtbot.waitUntil(lambda: panel._stack.mapToGlobal(QPoint()).y() > toggle_bottom)
            tabs_right = panel._tab_scroll.mapToGlobal(panel._tab_scroll.rect().topRight()).x()
            assert tabs_right < toggle.mapToGlobal(QPoint()).x()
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
        if chat.isAncestorOf(target):
            # 测试窗口里会话页盖到顶行（无边框布局未让出标题栏）时，该点不再是
            # 标题栏背景；直接对宿主窗口验证顶行拖动，别把会话栏里的项目名/
            # 标题按钮当成背景（点击它们是各自的菜单/面板语义）。
            target = tm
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
        drag_background(tm.mapFromGlobal(bar._workbench_btn.mapToGlobal(QPoint())).x() - 80)
        if expanded:
            # 页签有自己的拖放，仅空白区拖窗。
            tab = tm.workbench_panel._tab_buttons[0]
            drag(tab, tab.rect().center())
            assert not moves
            qtbot.waitUntil(lambda: tm.workbench_panel._tab_drag is None)

    editor = chat.title_edit._edit
    # 标题文字是下拉按钮，行尾空段仍只负责拖窗/双击最大化
    tail = QPoint(chat.title_edit.width() - 6, chat.title_edit.height() // 2)
    qtbot.mouseClick(chat.title_edit, Qt.LeftButton, pos=tail)
    assert editor.isHidden()
    qtbot.mouseDClick(chat.title_edit, Qt.LeftButton, pos=tail)
    qtbot.waitUntil(tm.isMaximized)
    assert editor.isHidden()
    qtbot.mouseDClick(chat.title_edit, Qt.LeftButton, pos=tail)
    qtbot.waitUntil(lambda: not tm.isMaximized())
    assert editor.isHidden()

    def select_rename():
        menu = QApplication.activePopupWidget()
        action = next(action for action in menu.actions() if action.text() == "重命名会话")
        qtbot.mouseClick(menu, Qt.LeftButton, pos=menu.actionGeometry(action).center())

    QTimer.singleShot(0, select_rename)
    chat.title_edit._menu_btn.click()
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
    qtbot.waitUntil(lambda: not bar.top_row_drag._ignore_drag)
    expanded = tm._tab_panel.isVisible()
    drag(toggle, toggle.rect().center())
    assert len(moves) == 1
    assert tm._tab_panel.isVisible() == expanded

@pytest.mark.ui
def test_title_click_menu_delay_and_double_click_maximizes(ui_session, qtbot, monkeypatch):
    """标题文字＝下拉按钮，但不能吃掉双击最大化。

    单击菜单延后 MENU_CLICK_DELAY_MS 才弹，给双击（MouseButtonDblClick）留判定窗；
    双击必须恢复窗口最大化且不弹菜单（2026-12-12 用户反馈「双击没法最大化」）。
    """
    window = ui_session
    tm = window.window()
    opened = []
    monkeypatch.setattr(QMenu, "exec_", lambda menu, pos: opened.append(menu))
    label = window.title_edit._label
    qtbot.waitUntil(lambda: label.isVisible() and label.width() > 0)

    assert not tm.isMaximized()
    qtbot.mouseDClick(label, Qt.LeftButton, pos=label.rect().center())
    qtbot.waitUntil(tm.isMaximized, timeout=3000)
    qtbot.wait(300)  # 越过单击菜单延迟窗：双击必须把待发菜单取消掉
    assert not opened

    qtbot.mouseDClick(label, Qt.LeftButton, pos=label.rect().center())
    qtbot.waitUntil(lambda: not tm.isMaximized(), timeout=3000)

    qtbot.waitUntil(lambda: label.width() > 0)
    opened.clear()
    qtbot.mouseClick(label, Qt.LeftButton, pos=label.rect().center())
    assert not opened  # 延迟窗内不应立即弹
    qtbot.waitUntil(lambda: len(opened) == 1, timeout=3000)



@pytest.mark.ui
def test_window_buttons_receive_hits_at_edges(ui_app, ui_session, qtbot):
    """窗口按钮四角必须由按钮自己接收命中，且按钮组仍挂在 titleBar 上。

    旧版会话标题浮层会把 window_controls 借到独立顶层窗上，才需要用
    WindowFromPoint 验证桌面 z 序；现在按钮组回到 titleBar 的普通子控件，
    Qt 命中即代表可点，桌面其他 topmost 应用不再参与判定。
    """
    if QApplication.platformName() != "windows":
        pytest.skip("只在 Windows 上检查窗口按钮命中")

    tm = ui_app["tm"]
    bar = tm.titleBar
    group = bar.window_controls
    tm.resize(1000, 680)
    qtbot.waitUntil(lambda: group.isVisible() and group.width() > 0, timeout=5000)
    assert bar.isAncestorOf(group)
    assert group.window() is tm

    for button in (bar._workbench_btn, bar.minBtn, bar.maxBtn, bar.closeBtn):
        assert button.isVisible()
        rect = button.rect().adjusted(1, 1, -1, -1)
        for point in (rect.topLeft(), rect.bottomRight(), rect.bottomLeft(), rect.topRight()):
            assert group.childAt(button.mapTo(group, point)) is button, (button, point)
