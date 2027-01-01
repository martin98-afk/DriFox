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
        qtbot.mouseClick(tm.titleBar._wb_full_btn, Qt.LeftButton)
        qtbot.waitUntil(lambda: page.isVisible() and not editor.isVisible())
        ui_capture(tm, "workbench-full")
        tab = panel._chat_tab
        origin = tab.mapTo(tm, QPoint())
        for _ in range(2):
            qtbot.mouseClick(tab, Qt.LeftButton)
            qtbot.waitUntil(lambda: editor.isVisible() and not page.isVisible())
            assert tm.is_workbench_fullscreen()
            assert editor.toPlainText() == "检查右侧工作台全屏切换"
            ui_capture(tm, "chat-full")
            assert tab.mapTo(tm, QPoint()) == origin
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
