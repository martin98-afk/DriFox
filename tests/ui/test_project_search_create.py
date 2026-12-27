"""通过项目菜单新建项目，沿用搜索词，确认前不写项目。"""

import pytest
from PyQt5.QtCore import Qt, QTimer

from plugins.qt_frontend.widgets.new_project_dialog import NewProjectDialog
from plugins.qt_frontend.widgets.project_tray import _ProjectMenu

pytestmark = pytest.mark.ui


@pytest.mark.parametrize("keyboard", [True, False])
def test_unmatched_project_opens_prefilled_dialog(ui_app, qtbot, keyboard, ui_capture):
    window = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    window._create_new_session()
    window._show_initial_welcome()
    current = window._current_project
    tray = window._project_tray
    qtbot.waitUntil(tray.handle.isVisible)
    qtbot.mouseClick(tray.handle, Qt.LeftButton)
    menu = next(m for m in tray.findChildren(_ProjectMenu) if m.isVisible())
    menu.search.setText("  星野相册  ")
    assert menu.empty.isVisible() and "回车" in menu.empty.text()
    observed = []

    def inspect_dialog():
        dialog = ui_app["tm"].findChild(NewProjectDialog)
        if dialog is not None and dialog.isVisible():
            timer.stop()
            try:
                observed.append((dialog.project_name, dialog._create_btn.text(), dialog._create_btn.isEnabled()))
                dialog.add_workspaces(["/tmp/photos", "/tmp/assets"])
                dialog._make_primary(1)
                observed.append(dialog.project_name)
                ui_capture(dialog.widget, "project-create")
            finally:
                dialog.reject()

    timer = QTimer()
    timer.timeout.connect(inspect_dialog)
    timer.start(100)
    try:
        if keyboard:
            qtbot.keyClick(menu.search, Qt.Key_Return)
        else:
            qtbot.mouseClick(menu.create_action, Qt.LeftButton)
        qtbot.waitUntil(lambda: len(observed) == 2)
    finally:
        timer.stop()
    assert observed == [("星野相册", "创建项目", True), "星野相册"]
    assert current == window._current_project
    assert "星野相册" not in window.history_manager.get_projects()
