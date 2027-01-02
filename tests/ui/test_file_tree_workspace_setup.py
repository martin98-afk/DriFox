"""从空白文件树配置已有项目的工作区，实际经过宿主保存与刷新。"""

from pathlib import Path

import pytest
from plugins.session_backend.services.clients import by_scope
from PyQt5.QtCore import Qt, QTimer

from tools.eol_guard import write_text_keep_eol

pytestmark = pytest.mark.ui


def test_bind_workspace_from_empty_tree(ui_app, qtbot, tmp_path, monkeypatch, ui_capture):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.widgets.new_project_dialog import NewProjectDialog, QFileDialog

    tm, win = ui_app["tm"], ui_app["chat_window"]
    qtbot.waitUntil(lambda: not win._initialization_in_progress, timeout=30000)
    registry = UIPluginRegistry.get_instance()
    loaded = registry.is_loaded("file-tree")
    assert registry.ensure_plugin_loaded("file-tree", Path(__file__).resolve().parents[2] / "plugins/file-tree")
    previous, docked = win._current_project, tm.is_workbench_visible()
    project = "文件树试用"
    original = tmp_path / "旧目录"
    original.mkdir()
    win._on_new_project_created(project, root_dir=str(original))
    try:
        assert tm.open_workbench_tab("file-tree")
        tree = tm.workbench_panel._plugin_widgets["file-tree"]
        qtbot.waitUntil(lambda: tree.isVisible() and tree._workspace.project == project)
        qtbot.waitUntil(lambda: tree._setup_workspace.isVisible())
        assert tree._new_file.isVisible() and tree._new_folder.isVisible()
        ui_capture(tm, "file-tree-empty")
        original.rename(tmp_path / "已移动")
        qtbot.mouseClick(tree._refresh_btn, Qt.LeftButton)
        ui_capture(tm, "file-tree-start")
        assert not tree._search_btn.isEnabled()
        assert not tree._folder_btn.isEnabled()
        assert not tree._create_btn.isEnabled()
        chosen = tmp_path / "资料"
        chosen.mkdir()
        write_text_keep_eol(chosen / "说明.txt", "工作区内容")
        monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(chosen))
        opened = []

        def interact():
            dlg = next((w for w in tm.findChildren(NewProjectDialog) if w.isVisible()), None)
            if dlg is None:
                return
            timer.stop()
            try:
                opened.append((dlg.project_name, dlg._name_edit.isReadOnly()))
                assert not dlg._create_btn.isEnabled()
                qtbot.mouseClick(dlg._row_at(0).replace, Qt.LeftButton)
                assert dlg._create_btn.isEnabled()
                ui_capture(dlg.widget, "file-tree-dialog")
                if len(opened) > 1:
                    qtbot.mouseClick(dlg._create_btn, Qt.LeftButton)
                    return
            finally:
                if dlg.widget.isEnabled():
                    dlg.reject()

        timer = QTimer()
        timer.timeout.connect(interact)
        for turn in (1, 2):
            timer.start(100)
            try:
                qtbot.mouseClick(tree._setup_workspace, Qt.LeftButton)
            finally:
                timer.stop()
            assert opened == [(project, True)] * turn
            if turn == 1:
                assert by_scope(win._window_id).backend.memory_manager.get_project_workspaces(project) == [original.as_posix()]
                assert tree._setup_workspace.isVisible()
        qtbot.waitUntil(lambda: tree._source_model.find_node(str(chosen / "说明.txt")) is not None)
        assert tree._tree_view.isVisible() and tree._folder_btn.isEnabled()
        assert by_scope(win._window_id).backend.memory_manager.get_project_workspaces(project) == [chosen.as_posix()]
        qtbot.mouseClick(tree._search_btn, Qt.LeftButton)
        assert tree._search_edit.isVisible()
        tree._search_edit.setText("说明")
        qtbot.waitUntil(lambda: tree._search_edit.accessibleDescription() == "匹配 1 项")
        ui_capture(tm, "file-tree-bound")
    finally:
        tm.set_workbench_visible(docked, animate=False)
        win._on_project_selected(previous)
        if not loaded:
            registry.unload_plugin("file-tree")
