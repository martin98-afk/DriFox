"""空会话欢迎插槽、项目选择器与普通会话之间的布局切换。"""

import pytest
from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtGui import QWheelEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from app.plugins.registries.ui_plugin_registry import UIPluginRegistry


@pytest.mark.ui
def test_welcome_viewport_and_session_header(ui_app, qtbot, monkeypatch):
    window = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    registry = UIPluginRegistry.get_instance()
    owner = "test-welcome-layout"
    registry.register_welcome_tab(owner, "long-page", "长页", lambda ctx: "<p>插件正文</p>" * 200)
    monkeypatch.setattr(window, "_first_run_enabled", False)
    monkeypatch.setattr(
        window.history_manager,
        "get_projects",
        lambda: ["DriFox", "AI弹幕软件", "DriFoxPlugins", "canvas_mind", "codegraph", "drifox-plugins"],
    )
    try:
        window._create_new_session()
        window._show_initial_welcome()
        card = window._welcome_card_cache[window._window_id]
        tray = window._project_tray
        viewport = window.chat_scroll_area.viewport()
        qtbot.waitUntil(lambda: card.isVisible() and tray.handle.isVisible())
        assert not window.title_edit.isVisible()
        composer_y = window.input_area.mapTo(window, QPoint()).y()
        tabs_y = card._welcome_tab_host.mapTo(window, QPoint()).y()
        QTest.mouseClick(tray.handle, Qt.LeftButton)
        menu = QApplication.activePopupWidget()
        assert menu is not None and menu.search.hasFocus()
        assert window.input_area.mapTo(window, QPoint()).y() == composer_y
        assert card._welcome_tab_host.mapTo(window, QPoint()).y() == tabs_y
        menu.search.setText("CANVAS")
        assert menu.projects.currentItem().text() == "canvas_mind"
        QTest.keyClick(menu.search, Qt.Key_Return)
        qtbot.waitUntil(lambda: window._current_project == "canvas_mind" and QApplication.activePopupWidget() is None)
        assert window.backend._current_project == "canvas_mind"
        window._show_initial_welcome()
        card = window._welcome_card_cache[window._window_id]

        card.set_welcome_mode("long-page")
        card.ensure_rendered()
        qtbot.waitUntil(lambda: card.viewer is not None and card.viewer._is_js_ready, timeout=30000)
        for height in (720, 570):
            ui_app["tm"].resize(1080, height)
            qtbot.waitUntil(lambda: card.geometry() == window.chat_layout.contentsRect())
            assert card.viewer.height() >= card.height() - card._welcome_tab_host.height() - 32
            assert card._welcome_tab_host.isVisible()
            assert card._welcome_tab_host.y() >= card._viewer_container.geometry().bottom()
            assert card.height() <= viewport.height()
            assert window.chat_scroll_area.verticalScrollBar().maximum() == 0

        view = card.viewer
        qtbot.waitUntil(lambda: view._inner_scroll_range()[1] > view.height(), timeout=10000)
        target = view.focusProxy()
        pos = target.rect().center()
        wheel = QWheelEvent(
            pos, target.mapToGlobal(pos), QPoint(), QPoint(0, -120), Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False
        )
        QApplication.sendEvent(target, wheel)
        qtbot.waitUntil(lambda: view._inner_scroll_range()[0] > 0, timeout=5000)

        session = window.session_manager.get_current_session()
        session.set_messages([{"role": "user", "content": "第一条消息"}])
        window._display_current_session()
        assert window.title_edit.isVisible() and window._share_btn.isVisible()
        assert window._project_branch_container.isVisible() and tray.isHidden()
        assert not window._project_label.isVisible()

        window._create_new_session()
        qtbot.waitUntil(lambda: tray.isVisible() and window._session_bar.isHidden(), timeout=10000)
    finally:
        registry.unload_plugin(owner)
