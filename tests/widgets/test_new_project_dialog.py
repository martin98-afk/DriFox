# -*- coding: utf-8 -*-
"""新建项目弹窗（Codex 风格）行为回归。

背景：项目浮层「新建项目」原先直接弹文件夹选择器，选完目录再弹一次名称
输入框，两步割裂。现改为单个卡片：项目名称 + 源文件夹同屏填写，创建按钮
做空名/重名即时校验。本文件锁定弹窗校验与信号契约，以及主窗口入口不再
直连 QFileDialog。
"""
import sys
from unittest.mock import MagicMock, patch

from PyQt5.QtWidgets import QApplication, QWidget


def _ensure_qapp():
    return QApplication.instance() or QApplication(sys.argv)


def _host():
    host = getattr(_host, "_instance", None)
    if host is None:
        host = QWidget()
        host.resize(1200, 800)
        host.show()
        QApplication.instance().processEvents()
        _host._instance = host
    return host


def _dialog(existing=()):
    from app.widgets.new_project_dialog import NewProjectDialog

    dlg = NewProjectDialog(parent=_host(), existing_projects=existing)
    dlg.show()
    QApplication.instance().processEvents()
    return dlg


class TestNewProjectDialog:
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

    def test_duplicate_name_blocks_create(self):
        dlg = _dialog(existing=["DriFox"])
        try:
            dlg._name_edit.setText("drifox")  # 大小写不敏感，对齐项目切换的匹配口径
            assert not dlg._create_btn.isEnabled()
            assert "已存在" in dlg._error_label.text()
            dlg._name_edit.setText("drifox-plugins")
            assert dlg._create_btn.isEnabled()
            assert dlg._error_label.text() == ""
        finally:
            dlg.close()

    def test_source_dir_fills_name_and_emits_path(self):
        dlg = _dialog()
        emitted = []
        dlg.created.connect(lambda name, path: emitted.append((name, path)))
        try:
            dlg.set_source_dir("/tmp/demo-project")
            assert dlg._name_edit.text() == "demo-project"
            assert dlg._source_dir == "/tmp/demo-project"
            dlg._try_create()
            assert emitted == [("demo-project", "/tmp/demo-project")]
        finally:
            dlg.close()

    def test_existing_name_kept_when_folder_picked(self):
        dlg = _dialog()
        try:
            dlg._name_edit.setText("my-project")
            dlg.set_source_dir("/tmp/another-dir")
            assert dlg._name_edit.text() == "my-project"
        finally:
            dlg.close()

    def test_clear_source_dir_restores_empty_state(self):
        dlg = _dialog()
        try:
            dlg.set_source_dir("/tmp/demo")
            dlg._clear_source_dir()
            assert dlg._source_dir == ""
            assert dlg._empty_state.isVisible()
            assert not dlg._picked_state.isVisible()
        finally:
            dlg.close()


class TestNewProjectEntry:
    def test_entry_opens_dialog_instead_of_file_dialog(self):
        """「新建项目」入口必须打开弹窗，不再直接弹文件夹选择器。"""
        from app.main_widget import OpenAIChatToolWindow

        host = MagicMock()
        host.history_manager.get_projects.return_value = ["DriFox"]
        with patch("app.widgets.new_project_dialog.NewProjectDialog") as dialog_cls:
            dialog = dialog_cls.return_value
            OpenAIChatToolWindow._on_project_open_folder_btn(host)

        dialog_cls.assert_called_once_with(parent=host.window(), existing_projects=["DriFox"])
        dialog.created.connect.assert_called_once_with(host._on_project_created_from_dialog)
        dialog.exec_.assert_called_once()

    def test_created_without_source_dir_uses_default_project_dir(self):
        from app.main_widget import OpenAIChatToolWindow

        host = MagicMock()
        OpenAIChatToolWindow._on_project_created_from_dialog(host, "demo", "")
        host._on_new_project_created.assert_called_once_with("demo")
        host._create_project_with_folder.assert_not_called()

    def test_created_with_source_dir_binds_folder(self):
        from app.main_widget import OpenAIChatToolWindow

        host = MagicMock()
        OpenAIChatToolWindow._on_project_created_from_dialog(host, "demo", "/tmp/demo")
        host._create_project_with_folder.assert_called_once_with("demo", "/tmp/demo")
        host._on_new_project_created.assert_not_called()
