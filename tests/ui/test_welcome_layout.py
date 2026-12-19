"""空会话欢迎插槽、项目选择器与普通会话之间的布局切换。"""

from pathlib import Path

import pytest
from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtGui import QWheelEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QLabel, QPushButton

from app.plugins.registries.ui_plugin_registry import UIPluginRegistry
from app.widgets.project_tray import _ProjectMenu


def _visible_menu(tray):
    """项目浮层是 Qt.Tool（不是 popup），activePopupWidget() 不命中，按可见子对象取。"""
    return next((m for m in tray.findChildren(_ProjectMenu) if m.isVisible()), None)


@pytest.mark.ui
def test_welcome_viewport_and_session_header(ui_app, qtbot, monkeypatch):
    window = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    registry = UIPluginRegistry.get_instance()
    owner = "test-welcome-layout"
    registry.register_welcome_tab(owner, "long-page", "长页", lambda ctx: "<p>插件正文</p>" * 200)
    monkeypatch.setattr(window, "_first_run_enabled", False)
    monkeypatch.setattr(window, "_update_branch", lambda: None)
    monkeypatch.setattr(
        window.history_manager,
        "get_projects",
        lambda: ["DriFox", "AI弹幕软件", "DriFoxPlugins", "canvas_mind", "codegraph", "drifox-plugins"],
    )
    fallback_branch = False
    try:
        window._create_new_session()
        window._show_initial_welcome()
        card = window._welcome_card_cache[window._window_id]
        tray = window._project_tray
        viewport = window.chat_scroll_area.viewport()
        qtbot.waitUntil(lambda: card.isVisible() and tray.handle.isVisible())
        assert not window.title_edit.isVisible()
        branch = window._branch_widget
        fallback_branch = branch is None
        if fallback_branch:
            branch = QLabel("dev", window._project_branch_container)
            monkeypatch.setattr(window, "_branch_widget", branch)
        branch.show()
        window._place_branch_widget()
        qtbot.waitUntil(lambda: branch.isVisible() and branch.x() > tray.handle.geometry().right())
        assert branch.x() - tray.handle.geometry().right() <= 9
        front = window._input_card_wrapper.geometry()
        surface = window._composer_tray
        assert surface.x() > front.left() and surface.geometry().right() < front.right()
        assert surface.geometry().bottom() - front.top() + 1 == surface.overlap
        composer_y = window.input_area.mapTo(window, QPoint()).y()
        tabs_y = card._welcome_tab_host.mapTo(window, QPoint()).y()
        QTest.mouseClick(tray.handle, Qt.LeftButton)
        menu = _visible_menu(tray)
        # 测试主窗口物理出屏，AppKit 不给离屏 Tool 窗口 key 状态，全局 focusWidget
        # 恒为 None；这里验证浮层内部焦点控件即可（屏内实测 search 同时持有全局焦点）。
        assert menu is not None and menu.focusWidget() is menu.search
        assert window.input_area.mapTo(window, QPoint()).y() == composer_y
        assert card._welcome_tab_host.mapTo(window, QPoint()).y() == tabs_y
        assert menu.windowFlags() & Qt.NoDropShadowWindowHint
        popup_pixels = menu.grab().toImage()
        rect = popup_pixels.rect()
        assert all(
            popup_pixels.pixelColor(point).alpha() == 0
            for point in (rect.topLeft(), rect.topRight(), rect.bottomLeft(), rect.bottomRight())
        )
        full_height = menu.height()
        popup_bottom = menu.geometry().bottom()
        menu.search.setText("no-such-project")
        assert menu.empty.isVisible() and menu.height() < full_height
        menu.search.setText("CANVAS")
        assert menu.geometry().bottom() == popup_bottom
        assert menu.projects.currentItem().text() == "canvas_mind"
        QTest.keyClick(menu.search, Qt.Key_Return)
        qtbot.waitUntil(lambda: window._current_project == "canvas_mind" and _visible_menu(tray) is None)
        assert window.backend._current_project == "canvas_mind"
        window._show_initial_welcome()
        card = window._welcome_card_cache[window._window_id]

        card.set_welcome_mode("long-page")
        card.ensure_rendered()
        qtbot.waitUntil(lambda: card.viewer is not None and card.viewer._is_js_ready, timeout=30000)
        for height in (720, 570):
            ui_app["tm"].resize(1080, height)
            qtbot.waitUntil(lambda: card.geometry() == window.chat_layout.contentsRect())
            assert card.viewer.mapTo(window.chat_scroll_area, QPoint()).y() == 0
            session_bar = window._session_bar
            assert session_bar.isVisible() and session_bar.height() == session_bar.WELCOME_BAND
            assert not session_bar.title_row.isVisible()
            qtbot.waitUntil(lambda: card.viewer.height() >= card.height() - card._welcome_tab_host.height() - 32)
            assert card._welcome_tab_host.isVisible()
            assert card._welcome_tab_host.y() >= card._viewer_container.geometry().bottom()
            assert card.height() <= viewport.height()
            assert window.chat_scroll_area.verticalScrollBar().maximum() == 0

        view = card.viewer
        qtbot.waitUntil(lambda: view._inner_scroll_range()[1] > view.height(), timeout=10000)
        target = view
        pos = target.rect().center()
        wheel = QWheelEvent(
            pos, target.mapToGlobal(pos), QPoint(), QPoint(0, -120), Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False
        )
        QApplication.sendEvent(target, wheel)
        qtbot.waitUntil(lambda: view._inner_scroll_range()[0] > 0, timeout=5000)

        session = window.session_manager.get_current_session()
        session.set_messages([{"role": "user", "content": "第一条消息"}])
        window._display_current_session()
        assert window.title_edit.isVisible() and window.title_edit._menu_btn.isVisible()
        frame = ui_app["tm"]._chat_frame
        header = window._session_bar
        bar = ui_app["tm"].titleBar
        if bar._is_mac:
            assert header.isAncestorOf(window.title_edit)
            assert header.mapToGlobal(header.rect().topLeft()).x() > bar.mapToGlobal(bar.rect().topLeft()).x()
        else:
            # 实心标题条是页面布局成员：占页面顶部一行，title_edit 在它内部。
            qtbot.waitUntil(lambda: header.isVisible() and header.isAncestorOf(window.title_edit))
        assert window._project_branch_container.isVisible() and tray.isHidden()
        assert branch.parentWidget() is window._project_branch_container
        # 会话页项目标识 = 文件夹 icon + 项目名（2026-12-12 起项目名常显）
        assert window._project_avatar.isVisible() and window._project_label.isVisible()

        window._create_new_session()
        qtbot.waitUntil(
            lambda: (
                tray.isVisible()
                and window._session_bar.height() == window._session_bar.WELCOME_BAND
                and not window._session_bar.title_row.isVisible()
            ),
            timeout=10000,
        )
        if bar._is_mac:
            assert window._session_bar.title_row.parentWidget() is window._session_bar
    finally:
        registry.unload_plugin(owner)
        if fallback_branch:
            branch.hide()
            branch.deleteLater()


@pytest.mark.ui
def test_welcome_temporary_scope_round_trip(ui_app, qtbot):
    window = ui_app["chat_window"]
    manager = ui_app["tm"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    window._create_new_session()
    window._show_initial_welcome()
    original_project = window._current_project
    original_tabs = set(manager._windows)

    def open_menu(tray):
        qtbot.waitUntil(tray.handle.isVisible)
        QTest.mouseClick(tray.handle, Qt.LeftButton)
        return _visible_menu(tray)

    try:
        menu = open_menu(window._project_tray)
        assert menu.temporary_action.y() > menu.projects.geometry().bottom()
        QTest.mouseClick(menu.temporary_action, Qt.LeftButton)
        qtbot.waitUntil(lambda: manager.get_current_window() is not window)
        temporary = manager.get_current_window()
        qtbot.waitUntil(lambda: not temporary._initialization_in_progress, timeout=30000)
        assert temporary._is_temp_scope and temporary.session_manager.get_current_session().is_temp
        assert temporary._project_tray.handle.text() == "临时会话"
        assert temporary._project_branch_container.isHidden()
        menu = open_menu(temporary._project_tray)
        item = menu.projects.item(0)
        QTest.mouseClick(menu.projects.viewport(), Qt.LeftButton, pos=menu.projects.visualItemRect(item).center())
        regular = manager.get_current_window()
        qtbot.waitUntil(lambda: not regular._initialization_in_progress, timeout=30000)
        assert regular is not temporary and regular is not window
        assert regular._current_project == original_project
        assert not regular.session_manager.get_current_session().is_temp
        assert temporary.session_manager.get_current_session().is_temp
    finally:
        for opened in reversed(manager._windows.copy()):
            if opened not in original_tabs:
                manager.remove_window(opened)


@pytest.mark.ui
def test_welcome_panel_triggers_toggle(ui_app, qtbot):
    window = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    registry = UIPluginRegistry.get_instance()
    loaded_here = []
    try:
        for name in ("history-manager", "worktree-manager"):
            if not registry.is_loaded(name):
                assert registry.load_plugin(name, Path(__file__).resolve().parents[2] / "plugins" / name)
                loaded_here.append(name)
        window._create_new_session()
        window._show_initial_welcome()
        window._install_titlebar_widgets()
        branch = window._branch_widget
        branch.show()
        for expected in (True, False, True, False):
            QTest.mouseClick(branch, Qt.LeftButton)
            page = registry.get_floating_card_widget("worktree-manager", main_widget=window)
            assert page is not None
            qtbot.waitUntil(lambda: page.isVisible() == expected)

        # 历史列表已打开时，第一次点管理应展开项目；再次点击才关闭整张卡。
        window._open_project_selector_panel()
        service = window._history_service()
        service.collapse_project_selector()
        for expected in (True, False, True):
            QTest.mouseClick(window._project_tray.handle, Qt.LeftButton)
            menu = _visible_menu(window._project_tray)
            action = next(button for button in menu.findChildren(QPushButton) if button.text() == "管理项目")
            QTest.mouseClick(action, Qt.LeftButton)
            qtbot.waitUntil(lambda: service.page.isVisible() == expected)
            assert service.page._project_panel_open == expected
    finally:
        for name in reversed(loaded_here):
            registry.unload_plugin(name)


@pytest.mark.ui
def test_conversation_status_shares_composer_tray(ui_app, qtbot, monkeypatch):
    window = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    window._set_welcome_layout(False)
    tray = window._composer_tray
    queue = window._queue_message_card
    undo = window._undo_delete_card
    pending = [{"id": "1", "text": "检查最新的修改并整理结果", "session_id": window._current_session_id}]
    monkeypatch.setattr(window, "_pending_message_queue", pending)
    try:
        window._refresh_queue_card()
        qtbot.waitUntil(lambda: queue.isVisible() and queue._header.isVisible())
        assert queue.parentWidget() is tray
        assert tray._members is None and tray.queue_button is None
        assert queue._hint_label.isVisible() and queue._count_label.isHidden()
        pending.extend(
            {"id": str(i), "text": f"排队消息 {i}", "session_id": window._current_session_id}
            for i in range(2, 9)
        )
        window._refresh_queue_card()
        qtbot.waitUntil(lambda: queue._scroll.verticalScrollBar().maximum() > 0)
        assert queue._count_label.isVisible() and queue._count_label.text() == "8 条"
        undo.set_entry("已撤销 11 条消息")
        undo.show_card()
        qtbot.waitUntil(lambda: undo.isVisible() and queue.geometry().bottom() < undo.geometry().top())
        assert undo.parentWidget() is tray
        assert undo._hint_label.isVisible() and undo.width() == tray.width()
        assert undo._restore_btn.isVisible() and undo._ttl_timer.isActive()
        assert tray.geometry().bottom() + 1 == window._input_card_wrapper.y() + tray.overlap
        window._pending_message_queue.clear()
        window._refresh_queue_card()
        qtbot.waitUntil(queue.isHidden)
        assert tray.isVisible() and undo.isVisible()
        undo.hide_card()
        qtbot.waitUntil(tray.isHidden)
    finally:
        window._pending_message_queue.clear()
        window._refresh_queue_card()
        undo.hide_card()
        window._set_welcome_layout(True)
