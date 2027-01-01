"""用真实对话窗口验证全屏页签、输入草稿与分栏恢复。"""

import pytest
from PyQt5.QtCore import QPoint, Qt


@pytest.mark.ui
def test_chat_and_workbench_share_fullscreen_tabs(ui_app, qtbot, ui_capture):
    tm, chat = ui_app["tm"], ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    panel = tm.workbench_panel
    size, shown = tm.size(), tm.is_workbench_visible()
    editor = chat.input_area
    draft = editor.toPlainText()
    try:
        tm.resize(1350, 800)
        tm.set_workbench_visible(True, animate=False)
        qtbot.waitUntil(lambda: not tm._resize_blocking and panel.isVisible())
        editor.setPlainText("检查右侧工作台全屏切换")
        before = tm._splitter.sizes()
        page = panel._stack.currentWidget()
        editor_width = editor.width()
        qtbot.mouseClick(tm.titleBar._wb_full_btn, Qt.LeftButton)
        qtbot.waitUntil(lambda: page.isVisible() and not editor.isVisible())
        ui_capture(tm, "workbench-full")
        assert editor.width() == editor_width
        tab = panel._chat_tab
        origin = tab.mapTo(tm, QPoint())
        arrow = panel._chat_exit_button.mapTo(tm, QPoint())
        for _ in range(2):
            qtbot.mouseClick(tab, Qt.LeftButton)
            qtbot.waitUntil(lambda: editor.isVisible() and not page.isVisible())
            assert tm.is_workbench_fullscreen()
            assert editor.toPlainText() == "检查右侧工作台全屏切换"
            ui_capture(tm, "chat-full")
            assert tab.mapTo(tm, QPoint()) == origin
            assert panel._chat_exit_button.mapTo(tm, QPoint()) == arrow
            # 离屏关闭工作台搜索菜单后，Qt 可以没有活动窗口。返回对话应始终把
            # 窗口内焦点交给输入框，主窗活动时还要能直接接收键盘事件。
            assert tm.focusWidget() is editor
            if tm.isActiveWindow():
                assert editor.hasFocus()
            qtbot.mouseClick(panel._tab_buttons[panel.current_tab()], Qt.LeftButton)
            qtbot.waitUntil(lambda: page.isVisible() and not editor.isVisible())
            assert tm.is_workbench_fullscreen()
        qtbot.mouseClick(tab, Qt.LeftButton)
        qtbot.mouseClick(panel._chat_exit_button, Qt.LeftButton)
        qtbot.waitUntil(lambda: editor.isVisible() and page.isVisible())
        ui_capture(tm, "workbench-restored")
        assert not tm.is_workbench_fullscreen()
        assert tm._splitter.sizes() == before
        assert editor is chat.input_area and editor.toPlainText() == "检查右侧工作台全屏切换"
    finally:
        tm.set_workbench_fullscreen(False)
        editor.setPlainText(draft)
        tm.set_workbench_visible(shown, animate=False)
        tm.resize(size)


@pytest.mark.ui
def test_existing_conversation_survives_fullscreen(ui_app, ui_session, qtbot, ui_capture):
    tm, chat = ui_app["tm"], ui_session
    panel = tm.workbench_panel
    size, shown = tm.size(), tm.is_workbench_visible()
    viewport = chat.chat_scroll_area.viewport()
    session = chat.session_manager.get_current_session()
    try:
        tm.resize(1470, 830)
        tm.set_workbench_visible(True, animate=False)
        qtbot.waitUntil(lambda: not tm._resize_blocking and viewport.isVisible())
        header = chat._session_bar
        assert chat.title_edit.isVisible() and header.message_overlap > 0
        width = viewport.width()
        tm.set_workbench_fullscreen(True)
        qtbot.wait(80)
        assert not viewport.isVisible() and viewport.width() == width
        qtbot.mouseClick(panel._chat_tab, Qt.LeftButton)
        qtbot.waitUntil(lambda: viewport.isVisible() and viewport.width() > width)
        ui_capture(tm, "conversation-full")
        assert chat.session_manager.get_current_session() is session
        assert panel._chat_tab.isVisible() and chat.input_area.isVisible()
        assert header.isHidden() and not chat.title_edit.isVisible()
        assert chat._chat_viewport.top == header.message_overlap == chat.chat_layout.contentsMargins().top() == 0
        chat._toggle_message_search()
        try:
            search = chat._message_search_bar
            search.input.setText("问题 0")
            qtbot.keyClick(search.input, Qt.Key_Return)
            qtbot.waitUntil(lambda: chat._message_search_active_card is not None)
            target = chat._message_search_active_card
            qtbot.waitUntil(
                lambda: target.isVisible()
                and search.geometry().bottom() < target.mapToGlobal(QPoint()).y()
                < chat.input_area.mapToGlobal(QPoint()).y()
            )
            assert chat.chat_layout.contentsMargins().top() > search.height()
        finally:
            chat._close_message_search()
        assert chat.chat_layout.contentsMargins().top() == 0
        qtbot.mouseClick(tm.titleBar._wb_full_btn, Qt.LeftButton)
        qtbot.waitUntil(lambda: viewport.isVisible() and panel.isVisible())
        assert not tm.is_workbench_fullscreen()
        assert viewport.width() == width
        assert chat.title_edit.isVisible()
        assert chat.chat_layout.contentsMargins().top() == header.message_overlap > header.height()
    finally:
        tm.set_workbench_fullscreen(False)
        tm.set_workbench_visible(shown, animate=False)
        tm.resize(size)


@pytest.mark.ui
@pytest.mark.parametrize("on_chat", [False, True])
def test_left_plugin_preserves_fullscreen(ui_app, qtbot, monkeypatch, ui_capture, on_chat):
    """全屏主页面与左侧插件共用窗口，开合中途也不能切回分栏或收起工作台。"""
    from pathlib import Path

    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.utils.design_tokens import Animations
    from plugins.qt_frontend.widgets.servo_view import servo_host_path

    if servo_host_path() is None:
        pytest.skip("需要 Servo 宿主")
    tm, chat = ui_app["tm"], ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    registry = UIPluginRegistry.get_instance()
    key = "capability-manager"
    loaded = registry.is_loaded(key)
    panel, slot = tm.workbench_panel, tm._global_left_wrapper
    size, shown = tm.size(), tm.is_workbench_visible()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    try:
        assert registry.ensure_plugin_loaded(key, Path(__file__).resolve().parents[2] / "plugins" / key)
        tm.resize(1470, 830)
        tm.set_workbench_visible(True, animate=False)
        qtbot.waitUntil(lambda: not tm._resize_blocking and panel.isVisible())
        width = tm._workbench_frame.width()
        tm.set_workbench_fullscreen(True)
        if on_chat:
            qtbot.mouseClick(panel._chat_tab, Qt.LeftButton)
        page = panel._stack.currentWidget()

        def check_page():
            assert tm.is_workbench_fullscreen() and not tm._wb_collapsed_by_squeeze
            assert panel._chat_tab.isVisible() and panel._chat_exit_button.isVisible()
            assert panel._stack.currentWidget() is page
            assert page.isVisible() != on_chat and chat.isVisible() == on_chat

        for opening in (True, False):
            tm._tab_panel._on_ui_plugin_clicked(key)
            qtbot.waitUntil(lambda: slot._host_animating)
            anim = tm._left_card_anim
            anim.setCurrentTime(anim.duration() // 2)
            check_page()
            qtbot.waitUntil(lambda: not slot._host_animating and slot.isVisible() == opening)
            check_page()
            if opening:
                plugin = registry.get_floating_card_widget(key, chat)
                qtbot.waitUntil(lambda: not plugin._waiting_for_content, timeout=15000)
                assert plugin.isVisible() and abs(slot.width() - slot.preferred_width()) <= 4
                ui_capture(tm, "left-plugin-chat" if on_chat else "left-plugin-workbench")
                # 插件占据一部分窗口，退出按钮按剩下的主页面宽度切换图文。
                frame = tm._chat_frame if on_chat else tm._workbench_frame
                tm.resize(tm.width() - frame.width() + 464, tm.height())
                qtbot.waitUntil(lambda: not tm._resize_blocking and not tm.titleBar._wb_full_btn.text())
                check_page()
                assert tm.width() > 600 and frame.width() < 600
                tab = panel._tab_buttons[panel.current_tab()]
                viewport = panel._tab_scroll.viewport()
                assert viewport.rect().contains(tab.rect().translated(tab.mapTo(viewport, QPoint())))
                tm.resize(1470, 830)
                qtbot.waitUntil(lambda: not tm._resize_blocking and tm.titleBar._wb_full_btn.text() == "退出全屏")
                check_page()
        qtbot.mouseClick(panel._chat_exit_button, Qt.LeftButton)
        assert not tm.is_workbench_fullscreen() and tm._workbench_frame.width() == width
    finally:
        registry.hide_floating_card_globally(key)
        qtbot.waitUntil(slot.isHidden)
        if not loaded:
            registry.unload_plugin(key)
        tm.set_workbench_fullscreen(False)
        tm.set_workbench_visible(shown, animate=False)
        tm.resize(size)
