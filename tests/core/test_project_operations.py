"""Exercise the same project storage commands used by the desktop capabilities."""

from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from plugins.qt_frontend.capabilities import history_core
from plugins.storage_backend.store.session_store import SessionStore
from plugins.storage_backend.utils import project_operations as operations


@pytest.fixture
def projects(tmp_path, monkeypatch):
    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(SessionStore, "_instance", None)
    store = SessionStore(str(tmp_path))
    monkeypatch.setattr(operations, "active", lambda: store)
    api = operations.ProjectOperations()
    api.get_projects = store.get_projects
    monkeypatch.setattr(history_core, "_history", lambda: api)
    try:
        yield api
    finally:
        store.close()


def test_bound_roots_and_stale_dialog(projects, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    original = [a.as_posix(), b.as_posix()]
    assert projects.bind_new_project("demo", original) == original[0]
    with pytest.raises(ValueError):
        projects.bind_new_project("Demo", original[::-1])
    read = history_core._project_read(SimpleNamespace(_current_workdir={"other": str(b)}))
    assert read["root_dirs"](["demo", "other"]) == {"demo": original[0]}
    assert projects.edit_project_settings("demo", "demo", original, original[::-1]) == original[1]
    with pytest.raises(ValueError):
        projects.edit_project_settings("demo", "demo", original, [original[0]])
    assert projects.project_workspaces("demo") == original[::-1]
    with pytest.raises(ValueError):
        projects.replace_additional_workspace("demo", original[1], original[0])
    with pytest.raises(ValueError):
        projects.edit_project_settings("demo", "other", original[::-1], original, workspaces_only=True)
    root = projects.edit_project_settings("demo", "demo", original[::-1], [])
    assert root == (tmp_path / "workspaces" / "demo").as_posix()
    assert projects.project_workspaces("demo") == [root]


def test_default_root_and_symlinks(projects, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    with pytest.raises(ValueError):
        projects.ensure_project_root("../outside")
    link = tmp_path / "workspaces" / "demo"
    link.parent.mkdir(exist_ok=True)
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks unavailable")
    with pytest.raises(ValueError):
        projects.ensure_project_root("demo")
    with pytest.raises(ValueError):
        projects.bind_new_project("alias", [link.as_posix(), outside.as_posix()])
    assert projects.project_workspaces("alias") == []
    assert projects.bind_new_project("chosen", [link.as_posix()]) == link.as_posix()


def test_plugin_path_requires_confirmation():
    host = Mock()
    host._on_project_open_folder_btn.return_value = False
    assert not history_core._project_write(host)["create"]("demo", "/hint")
    host._on_new_project_created.assert_not_called()
    host._on_project_open_folder_btn.assert_called_once_with("/hint", suggested_name="demo")


def test_workspace_dialog_rechecks_current_window():
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    host = Mock(_current_project="demo", _is_temp_scope=False)
    host.history_manager.project_workspaces.return_value = []
    with patch("plugins.qt_frontend.widgets.new_project_dialog.NewProjectDialog") as cls:
        dialog = cls.return_value
        dialog.workspaces = ["/chosen"]

        def switch():
            host._current_project = "other"
            return 1

        dialog.exec_.side_effect = switch
        assert OpenAIChatToolWindow._on_edit_project(host, "demo", workspaces_only=True) is None
    host.history_manager.edit_project_settings.assert_not_called()
