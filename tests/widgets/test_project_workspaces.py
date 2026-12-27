"""跨工作区文件选择、项目上下文与编辑项目联动。"""

from importlib import import_module
from types import SimpleNamespace
from unittest.mock import MagicMock, patch


def test_mention_browses_same_named_workspaces_and_preserves_paths(tmp_path):
    from plugins.qt_frontend.widgets.cards.floating.file_mention_card import FileMentionCard

    roots = [tmp_path / parent / "src" for parent in ("a", "b")]
    for root in roots:
        root.mkdir(parents=True)
        (root / "demo.py").touch()
        (root / "subdir").mkdir()
    (roots[1] / ".gitignore").write_bytes(b"subdir/\n")
    items, _, _, truncated = FileMentionCard._scan_workspaces([str(p) for p in roots], 100)
    assert not truncated
    by_rel = {item["relative_path"]: item["path"] for item in items}
    assert by_rel["src/demo.py"] == str(roots[0] / "demo.py")
    assert by_rel["src (2)/demo.py"] == str(roots[1] / "demo.py")
    assert "src/subdir" in by_rel and "src (2)/subdir" not in by_rel
    card = FileMentionCard()
    card.set_root_dir(str(roots[0]), [str(roots[1])])
    card._file_cache = items
    card._cache_dirty = False
    assert card._resolve_browse_rel("src (2)") == "src (2)"
    assert card.resolve_mention_path("src (2)/demo.py") == str(roots[1] / "demo.py")
    assert card.resolve_mention_path("demo.py") == str(roots[0] / "demo.py")
    card.set_root_dir(str(roots[0]))
    assert card._cache_dirty and not card._file_cache
    card.deleteLater()


def test_project_context_follows_session_and_excludes_temp_or_independent_worktree(monkeypatch):
    from plugins.conversation_engine.core.conversation.backend import ChatBackend
    from plugins.conversation_engine.core.conversation.memory_manager import MemoryManagerCore
    from plugins.foundation.utils.git_worktree import GitWorktreeDetector

    notes = import_module("plugins.assistant_hub.hooks.project_notes")
    monkeypatch.setattr(GitWorktreeDetector, "get_repo_info_stale_while_revalidate", lambda *a, **kw: None)
    monkeypatch.setattr(notes, "_build_git_status_block", lambda path: "")
    memory = MemoryManagerCore.__new__(MemoryManagerCore)
    memory._workdir_repo = MagicMock()
    memory._workdir_repo.get_workspaces.return_value = ["/src", "/docs", "/api"]
    backend = MagicMock()
    backend._memory_manager = memory
    backend.get_session_project.return_value = "demo"
    backend.get_session_workdir.return_value = "/src"
    session = SimpleNamespace(is_temp=False)
    backend.get_current_session.return_value = session
    build = ChatBackend._build_worktree_context_dict
    ctx = build(backend, "sid")
    assert ctx["additional_workspaces"] == ["/docs", "/api"]
    memory._workdir_repo.get_workspaces.assert_called_once_with("demo")
    prompt = notes.hook_context("PreUserMessage", ctx)
    assert "/src" in prompt and "/docs" in prompt and "/api" in prompt
    session.is_temp = True
    assert "additional_workspaces" not in build(backend, "sid")
    session.is_temp = False
    backend.get_session_workdir.return_value = "/independent"
    assert "additional_workspaces" not in build(backend, "sid")


def test_history_edit_updates_project_preferences_and_filter(monkeypatch):
    web = import_module("plugins.history-manager.ui.history_web_page")
    from plugins.session_storage.capabilities.history_core import _project_write

    host = MagicMock()
    host._on_edit_project.return_value = "new"
    api = _project_write(host)
    monkeypatch.setattr(web, "_api", lambda cap: api if cap == "project.write" else None)
    page = MagicMock()
    page._filter = "old"
    page._preferences = {key: ["other", "old"] for key in ("pinned", "folded", "hidden", "order")}
    page._preferences["aliases"] = {"old": "alias"}
    page._result = web.HistoryPage._result
    assert web.HistoryPage.rpc_project(page, "edit", "old") == {"ok": True}
    host._on_edit_project.assert_called_once_with("old")
    assert page._filter == "new"
    for key in ("pinned", "folded", "hidden", "order"):
        assert page._preferences[key] == ["other", "new"]
    assert page._preferences["aliases"] == {}
    page._save_preferences.assert_called_once()


def test_change_project_root_refreshes_only_matching_windows():
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    active, other = MagicMock(), MagicMock()
    for win in (active, other):
        win._is_destroyed = False
        win._current_workdir = {"demo": "/before", "other": "/unrelated"}
        win._team_run_id = ""
        win.cfg.enable_tab_manager.value = False
    active._current_project, other._current_project = "demo", "other"
    session = SimpleNamespace(originating_project="demo", metadata={}, is_temp=False)
    other.backend.session_manager.get_all_sessions.return_value = [session]
    with (
        patch("plugins.qt_frontend.window_registry.alive_window_instances", return_value=[active, other]),
        patch("plugins.foundation.utils.app_state.get", return_value="other"),
    ):
        OpenAIChatToolWindow._on_project_renamed(active, "demo", "new", "/after")
    assert session.originating_project == "new"
    assert session.metadata == {"project": "new", "workdir": "/after"}
    assert active._current_project == "new"
    assert other._current_project == "other"
    assert active._current_workdir == other._current_workdir == {"new": "/after", "other": "/unrelated"}
    active._sync_working_directory.assert_called_once()
    other._sync_working_directory.assert_not_called()
