"""Read-only project projection does not expose a Git runner or write authority."""

from pathlib import Path
from unittest.mock import Mock

import pytest

from plugins.foundation.utils import project_meta
from plugins.foundation.utils.git_worktree import GitWorktreeDetector


def test_workspace_projection_normalizes_once_and_keeps_registered_paths(monkeypatch, tmp_path):
    root = tmp_path / "project"
    child = root / "sub"
    child.mkdir(parents=True)
    valid = Mock(return_value=False)
    monkeypatch.setattr(GitWorktreeDetector, "is_valid_worktree_link", valid)
    index = project_meta.registered_worktree_index([str(root)])
    assert project_meta.session_worktree_node(str(root), index) == str(root)
    assert project_meta.session_worktree_node(str(child), index) == str(root)
    assert project_meta.session_worktree_node(str(root / "missing"), index) == ""
    valid.assert_not_called()
    assert project_meta.session_worktree_node(str(root), []) == ""
    valid.assert_called_once_with(str(root))


def test_workspace_projection_never_creates_directory_or_claims_outside_roots(tmp_path):
    root = tmp_path / "workspaces"
    root.mkdir()
    outside = tmp_path / "other"
    outside.mkdir()
    missing = root / "missing"
    assert project_meta.inside_workspace_roots(str(missing), [root])
    assert not project_meta.inside_workspace_roots(str(root / ".." / "other" / "missing"), [root])
    assert project_meta.recover_workspace_location(str(missing)) is None
    assert not missing.exists()
    symlink = root / "escape"
    try:
        symlink.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks unavailable")
    assert not project_meta.inside_workspace_roots(str(symlink / "missing"), [root])
    assert not (outside / "missing").exists()


def test_desktop_contract_exposes_only_fixed_projection(monkeypatch, tmp_path):
    from plugins.qt_frontend.dependencies import project_meta as service

    probe = Mock(return_value=str(tmp_path))
    branch = Mock(return_value="feature")
    monkeypatch.setattr(GitWorktreeDetector, "detect_git", probe)
    monkeypatch.setattr(GitWorktreeDetector, "get_current_branch", branch)
    assert service.workspace_branch(str(tmp_path)) == "feature"
    probe.assert_called_once_with(str(tmp_path))
    branch.assert_called_once_with(str(tmp_path))
    with pytest.raises((AttributeError, LookupError, ValueError, PermissionError)):
        service.run_git(["status"], str(tmp_path))


def test_qt_no_raw_worktree_manager_grant():
    import ast
    import json

    root = Path(__file__).resolve().parents[2] / "plugins/qt_frontend"
    manifest = json.loads((root / ".drifox-plugin/plugin.json").read_bytes())
    assert "service.foundation:git_worktree" not in manifest["capabilities"]
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_bytes(), str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and (node.module or "").endswith("dependencies"):
                assert "git_worktree" not in {a.name for a in node.names}, path
