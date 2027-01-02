# -*- coding: utf-8 -*-
"""新建与编辑项目的工作区、校验及主窗口入口。"""

from unittest.mock import MagicMock, patch

from PyQt5.QtWidgets import QApplication, QWidget

from tests.main_window_source import method_module


def _host():
    host = getattr(_host, "_instance", None)
    if host is None:
        host = QWidget()
        host.resize(1200, 800)
        host.show()
        QApplication.instance().processEvents()
        _host._instance = host
    return host


def _dialog(existing=(), **kwargs):
    from plugins.qt_frontend.widgets.new_project_dialog import NewProjectDialog

    dlg = NewProjectDialog(parent=_host(), existing_projects=existing, **kwargs)
    dlg.show()
    QApplication.instance().processEvents()
    return dlg


class TestNewProjectDialog:
    def test_replace_workspace_preserves_order_and_rejects_duplicate(self, tmp_path):
        paths = [str(tmp_path / name) for name in ("主目录", "参考", "新目录")]
        dlg = _dialog(project_name="示例", workspaces=paths[:2])
        try:
            dlg.edit_workspaces_only()
            with patch.object(dlg, "_pick_directory", side_effect=["", paths[0], paths[2], paths[1]]):
                for _ in range(2):
                    dlg._row_at(1).replace.click()
                    assert dlg.workspaces == paths[:2]
                    assert not dlg._create_btn.isEnabled()
                assert "已在工作区列表" in dlg._error_label.text()
                dlg._row_at(1).replace.click()
                assert dlg.workspaces == [paths[0], paths[2]]
                assert dlg._create_btn.isEnabled()
                assert dlg.project_name == "示例"
                dlg._row_at(1).replace.click()
                assert not dlg._create_btn.isEnabled()
        finally:
            dlg.close()

    def test_create_disabled_until_name_entered(self):
        dlg = _dialog()
        try:
            assert not dlg._create_btn.isEnabled()
            dlg._name_edit.setText("demo")
            assert dlg._create_btn.isEnabled()
            dlg._name_edit.setText("   ")
            assert not dlg._create_btn.isEnabled()
        finally:
            dlg.close()

    def test_default_folder_requires_one_name_even_on_return(self):
        dlg = _dialog()
        created = []
        dlg.created.connect(lambda name, paths: created.append((name, paths)))
        try:
            for name in (".", "..", "组/手册", r"组\手册"):
                dlg._name_edit.setText(name)
                assert not dlg._create_btn.isEnabled()
                dlg._name_edit.returnPressed.emit()
                assert not created and "添加文件夹" in dlg._error_label.text()
            dlg.add_workspaces(["/tmp/docs"])
            assert dlg._create_btn.isEnabled()
            dlg._remove_workspace(0)
            assert not dlg._create_btn.isEnabled()
        finally:
            dlg.close()

    def test_duplicate_name_blocks_create(self):
        dlg = _dialog(existing=["DriFox"])
        try:
            dlg._name_edit.setText("drifox")  # 大小写不敏感，对齐项目切换的匹配口径
            assert not dlg._create_btn.isEnabled()
            assert "已存在" in dlg._error_label.text()
            dlg._name_edit.setText("drifox-plugins")
            assert dlg._create_btn.isEnabled()
            assert "已存在" not in dlg._error_label.text()
        finally:
            dlg.close()

    def test_source_dir_fills_name_and_emits_path(self):
        dlg = _dialog()
        emitted = []
        dlg.created.connect(lambda name, path: emitted.append((name, path)))
        try:
            dlg.add_workspaces(["/tmp/demo-project"])
            assert dlg._name_edit.text() == "demo-project"
            assert dlg.workspaces == ["/tmp/demo-project"]
            dlg._try_create()
            assert emitted == [("demo-project", ["/tmp/demo-project"])]
        finally:
            dlg.close()

    def test_suggested_name_tracks_primary_folder_until_manually_edited(self):
        dlg = _dialog(["server"])
        try:
            dlg.add_workspaces(["/tmp/docs", "/tmp/server", "/tmp/web"])
            dlg._make_primary(1)
            assert dlg.project_name == "server"
            assert not dlg._create_btn.isEnabled()
            dlg._remove_workspace(0)
            assert dlg.project_name == "docs" and dlg._create_btn.isEnabled()
            dlg._name_edit.setText("我的项目")
            dlg._make_primary(1)
            dlg._remove_workspace(0)
            assert dlg.project_name == "我的项目"
        finally:
            dlg.close()

    def test_existing_name_kept_when_folder_picked(self):
        dlg = _dialog()
        try:
            dlg._name_edit.setText("my-project")
            dlg.add_workspaces(["/tmp/another-dir"])
            assert dlg._name_edit.text() == "my-project"
        finally:
            dlg.close()

    def test_clear_source_dir_restores_empty_state(self):
        dlg = _dialog()
        try:
            dlg.add_workspaces(["/tmp/demo"])
            dlg._remove_workspace(0)
            assert dlg.workspaces == []
            assert dlg._empty_state.isVisible()
            assert not dlg._picked_state.isVisible()
        finally:
            dlg.close()

    def test_add_promote_remove_and_edit(self):
        dlg = _dialog(["demo", "other"], project_name="demo", workspaces=["/tmp/foo", "/tmp/bar"])
        try:
            assert dlg.project_name == "demo"
            assert dlg._create_btn.isEnabled()
            assert dlg._create_btn.text() == "保存"
            dlg.add_workspaces(["/tmp/foo/", "/tmp/baz"])
            assert dlg.workspaces == ["/tmp/foo", "/tmp/bar", "/tmp/baz"]
            dlg._make_primary(2)
            dlg._remove_workspace(1)
            assert dlg.workspaces == ["/tmp/baz", "/tmp/bar"]
            assert dlg.project_name == "demo"
            dlg._name_edit.setText("OTHER")
            assert not dlg._create_btn.isEnabled()
            from PyQt5.QtCore import QTimer

            dlg._name_edit.setText("new")
            QTimer.singleShot(0, dlg._try_create)
            assert dlg.exec_() == dlg.Accepted
        finally:
            dlg.close()

    def test_choose_folder_uses_native_directory_dialog(self, tmp_path):
        picked = str(tmp_path / "one")
        (tmp_path / "one").mkdir()
        dlg = _dialog()
        try:
            with patch(
                "plugins.qt_frontend.widgets.new_project_dialog.QFileDialog.getExistingDirectory", return_value=picked
            ) as picker:
                dlg._choose_folder()
            picker.assert_called_once()
            assert dlg.workspaces == [picked.replace("\\", "/")]
        finally:
            dlg.close()

    def test_long_path_stays_inside_scroll_area(self):
        long_path = "/tmp/" + "/".join(["very-long-directory-name"] * 8)
        dlg = _dialog(workspaces=[long_path])
        try:
            QApplication.instance().processEvents()
            content = dlg._picked_state.widget()
            assert content is not None
            assert content.width() <= dlg._picked_state.viewport().width()
            from plugins.qt_frontend.widgets.new_project_dialog import _ElidedLabel

            labels = [label for label in content.findChildren(_ElidedLabel) if label.text()]
            assert labels
            for label in labels:
                assert label.width() <= content.width()
                assert label.fontMetrics().horizontalAdvance(label.text()) <= label.width() + 2
        finally:
            dlg.close()

    def test_edit_original_name_not_treated_as_duplicate(self):
        dlg = _dialog(["demo", "other"], project_name=" DEMO ", workspaces=["/tmp/foo"])
        try:
            assert dlg._create_btn.isEnabled()
            assert "已存在" not in dlg._error_label.text()
        finally:
            dlg.close()


class TestNewProjectEntry:
    def test_entry_opens_dialog_instead_of_file_dialog(self):
        """「新建项目」入口必须打开弹窗，不再直接弹文件夹选择器。"""
        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        host = MagicMock()
        host.history_manager.get_projects.return_value = ["DriFox"]
        with patch("plugins.qt_frontend.widgets.new_project_dialog.NewProjectDialog") as dialog_cls:
            dialog = dialog_cls.return_value
            dialog.exec_.return_value = 0
            OpenAIChatToolWindow._on_project_open_folder_btn(host)

        dialog_cls.assert_called_once_with(parent=host.window(), existing_projects=["DriFox"])
        host._on_project_created_from_dialog.assert_not_called()
        dialog.exec_.assert_called_once()

    def test_created_without_source_dir_uses_default_project_dir(self):
        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        host = MagicMock()
        OpenAIChatToolWindow._on_project_created_from_dialog(host, "demo", [])
        host._on_new_project_created.assert_called_once_with("demo")
        host.backend.memory_manager.set_project_workspaces.assert_not_called()

    def test_created_with_workspaces_binds_before_switching(self):
        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        host = MagicMock()
        paths = ["/tmp/demo", "/tmp/api"]
        with patch.object(method_module("_on_project_created_from_dialog"), "InfoBar") as notice:
            OpenAIChatToolWindow._on_project_created_from_dialog(host, "demo", paths)
        notice.success.assert_called_once()
        notice.error.assert_not_called()
        host._on_new_project_created.assert_called_once_with("demo", workspaces=paths)
        host.backend.tool_resources.set_workdir.assert_not_called()

    def test_edit_workspace_only_and_cancel(self):
        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        host = MagicMock()
        memory = host.history_manager
        memory.project_workspaces.return_value = ["/tmp/original"]
        host.history_manager.get_projects.return_value = ["demo"]
        with patch("plugins.qt_frontend.widgets.new_project_dialog.NewProjectDialog") as dialog_cls:
            dialog = dialog_cls.return_value
            dialog.project_name = "demo"
            memory.edit_project_settings.return_value = "/tmp/new"
            dialog.workspaces = ["/tmp/new", "/tmp/api"]
            dialog.exec_.return_value = 0
            assert OpenAIChatToolWindow._on_edit_project(host, "demo") == "demo"
            dialog_cls.assert_called_once_with(
                parent=host.window(), existing_projects=["demo"], project_name="demo", workspaces=["/tmp/original"]
            )
            memory.edit_project_settings.assert_not_called()
            dialog.exec_.return_value = 1
            assert OpenAIChatToolWindow._on_edit_project(host, "demo") == "demo"
            memory.edit_project_settings.assert_called_once_with(
                "demo", "demo", ["/tmp/original"], dialog.workspaces, workspaces_only=False
            )
            host.history_manager.rename_project.assert_not_called()
            host._on_project_renamed.assert_called_once_with("demo", "demo", "/tmp/new")
            host._on_new_project_created.assert_not_called()

    def test_rename_and_rebind_from_same_dialog(self):
        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        host = MagicMock()
        memory = host.history_manager
        memory.project_workspaces.return_value = ["/tmp/old"]
        with patch("plugins.qt_frontend.widgets.new_project_dialog.NewProjectDialog") as dialog_cls:
            dialog = dialog_cls.return_value
            dialog.exec_.return_value = 1
            dialog.project_name = "renamed"
            memory.edit_project_settings.return_value = "/tmp/new"
            dialog.workspaces = ["/tmp/new", "/tmp/docs"]
            assert OpenAIChatToolWindow._on_edit_project(host, "demo") == "renamed"
            memory.edit_project_settings.assert_called_once_with(
                "demo", "renamed", ["/tmp/old"], dialog.workspaces, workspaces_only=False
            )
            host._on_project_renamed.assert_called_once_with("demo", "renamed", "/tmp/new")

    def test_remove_all_requests_default_directory(self):
        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        host = MagicMock()
        memory = host.history_manager
        memory.project_workspaces.return_value = ["/tmp/one", "/tmp/two"]
        with patch("plugins.qt_frontend.widgets.new_project_dialog.NewProjectDialog") as dialog_cls:
            dialog = dialog_cls.return_value
            dialog.exec_.return_value = 1
            dialog.project_name = "demo"
            dialog.workspaces = []
            assert OpenAIChatToolWindow._on_edit_project(host, "demo") == "demo"
        memory.edit_project_settings.assert_called_once_with(
            "demo", "demo", ["/tmp/one", "/tmp/two"], [], workspaces_only=False
        )
