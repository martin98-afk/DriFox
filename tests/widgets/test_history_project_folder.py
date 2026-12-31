"""历史会话项目菜单打开目录，隔离系统文件管理器。"""

from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.qt_frontend.capabilities.history_core import _project_write
from tests.main_window_source import method_module


@pytest.fixture
def folder_action(monkeypatch):
    from plugins.qt_frontend import main_widget

    class Host:
        _build_project_root_dir_map = main_widget.OpenAIChatToolWindow._build_project_root_dir_map
        _on_open_project_folder = main_widget.OpenAIChatToolWindow._on_open_project_folder

    host = Host()
    host.backend = SimpleNamespace(memory_manager=Mock())
    host.backend.memory_manager.get_working_directory.return_value = None
    host._current_workdir = {}
    host.window = Mock()
    desktop = Mock()
    warning = Mock()
    project = method_module("_on_open_project_folder")
    monkeypatch.setattr(project, "QDesktopServices", desktop)
    monkeypatch.setattr(project.InfoBar, "warning", warning)
    return host, _project_write(host)["open_folder"], desktop.openUrl, warning


def test_history_menu_opens_selected_project_by_name(folder_action, tmp_path, monkeypatch):
    host, open_folder, open_url, warning = folder_action
    host._current_workdir["当前项目"] = str(tmp_path)
    target = tmp_path / "选中项目 #1"
    target.mkdir()
    host.backend.memory_manager.get_working_directory.return_value = str(target)
    web = import_module("plugins.history-manager.ui.history_web_page")
    monkeypatch.setattr(web, "_api", {"project.write": {"open_folder": open_folder}}.get)
    page = SimpleNamespace(_result=web.HistoryPage._result)

    web.HistoryPage.rpc_project(page, action="open_folder", project="选中项目")

    host.backend.memory_manager.get_working_directory.assert_called_once_with("选中项目")
    open_url.assert_called_once()
    assert open_url.call_args.args[0].toLocalFile() == str(target)
    warning.assert_not_called()


def test_history_menu_uses_cached_directory(folder_action, tmp_path):
    host, open_folder, open_url, _ = folder_action
    host._current_workdir["项目"] = str(tmp_path)
    open_folder("项目")
    assert open_url.call_args.args[0].toLocalFile() == str(tmp_path)


def test_explicit_directory_skips_lookup_and_reports_open_failure(folder_action, tmp_path):
    host, open_folder, open_url, warning = folder_action
    open_url.return_value = False
    open_folder("项目", str(tmp_path))
    host.backend.memory_manager.get_working_directory.assert_not_called()
    open_url.assert_called_once()
    warning.assert_called_once()


@pytest.mark.parametrize("directory", [None, "已删除"])
def test_missing_directory_warns_without_opening(folder_action, tmp_path, directory):
    host, open_folder, open_url, warning = folder_action
    if directory:
        host._current_workdir["项目"] = str(tmp_path / directory)
    open_folder("项目")
    open_url.assert_not_called()
    warning.assert_called_once()
    assert "项目" in warning.call_args.kwargs["content"]
