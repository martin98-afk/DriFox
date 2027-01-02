"""多工作区选择、文件定位与工作树写回。"""

import os
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock

from PyQt5.QtCore import Qt

from plugins.session_backend.core.conversation.memory_manager import MemoryManagerCore
from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
from plugins.qt_frontend.widgets.workspace_selector import WorkspaceSelector


def _project(tmp_path):
    roots = [tmp_path / parent / "src" for parent in ("a", "b")]
    for path in roots:
        path.mkdir(parents=True)
    paths = list(map(str, roots))
    memory = MemoryManagerCore.__new__(MemoryManagerCore)
    repo = memory._workdir_repo = Mock()
    repo.get_workspaces.side_effect = lambda project: paths.copy()

    def save(project, updated):
        assert project == "demo"
        paths[:] = updated
        return True

    repo.set_workspaces.side_effect = save
    host = SimpleNamespace(
        backend=SimpleNamespace(memory_manager=memory),
        _current_project="demo",
        _resolve_project_workdir=lambda: paths[0],
        _notify_project_workspaces_changed=Mock(),
        _switch_to_worktree=Mock(),
        _on_working_dir_changed=Mock(),
    )
    from plugins.storage_backend.utils.project_operations import ProjectOperations

    host.history_manager = ProjectOperations()
    host._replace_additional_workspace = OpenAIChatToolWindow._replace_additional_workspace.__get__(host)
    ctx = dict(project_root=paths[0], project_name="demo", backend=host.backend, main_widget=host)
    return paths, host, ctx


def test_selector_search_and_isolation(qtbot, tmp_path):
    paths, host, _ = _project(tmp_path)
    picker = WorkspaceSelector()
    qtbot.addWidget(picker)
    picker.set_paths("demo", paths)
    picker.show()
    qtbot.mouseClick(picker, Qt.MouseButton.LeftButton)
    assert picker.popup_visible()
    popup = picker._menu
    assert popup is not None
    popup.search.setText("src (2)")
    first = popup.projects.item(0)
    assert first is not None and first.isHidden()
    qtbot.keyClick(popup.search, Qt.Key.Key_Return)
    assert picker.currentData() == paths[1] and not picker.popup_visible()
    assert picker.set_paths("demo", paths) == paths[1]
    assert picker.set_paths("other", paths) == paths[0]
    host._is_temp_scope = True
    assert picker.roots("demo", paths[0], host.backend, host) == paths[:1]
    host._is_temp_scope = False
    assert picker.roots("demo", paths[1], host.backend, host) == paths[1:]


def test_file_tree_reveal_switch_and_unbind(qtbot, tmp_path):
    paths, host, ctx = _project(tmp_path)
    target = tmp_path / "b" / "src" / "demo.txt"
    target.write_bytes(b"demo")
    module = import_module("plugins.file-tree.ui.cards")
    card = module.FileTreeCard(context={**ctx, "context_provider": lambda: ctx})
    qtbot.addWidget(card)
    card.show()
    qtbot.waitUntil(lambda: card._worker_thread is None)
    assert card.preview_path(str(target))
    qtbot.waitUntil(lambda: card._worker_thread is None)
    assert card._source_model.project_root() == paths[1]
    assert not card._pending_reveal_path
    card._close_preview()
    card.refresh_data()
    assert card._project_root == paths[1]
    card._search_edit.setText("demo")
    paths.pop()
    card.on_project_changed("demo", paths[0])
    qtbot.waitUntil(lambda: card._worker_thread is None)
    assert card._workspace.isHidden() and not card._search_edit.text()
    assert card._source_model.project_root() == paths[0]
    host._on_working_dir_changed.assert_not_called()


def test_worktree_page_only_updates_selected_binding(qtbot, tmp_path, monkeypatch):
    from plugins.storage_backend.utils import project_operations

    monkeypatch.setattr(
        project_operations, "active", lambda: SimpleNamespace(project_workdir=host.backend.memory_manager._workdir_repo)
    )
    paths, host, ctx = _project(tmp_path)
    module = import_module("plugins.worktree-manager.ui.worktree_page")
    monkeypatch.setattr(module, "_PAGE_POOL", Mock())
    page = module.SystemWorktreePage()
    qtbot.addWidget(page)
    page.set_context_provider(lambda: ctx)
    page.refresh_data()
    initial = tuple(paths)
    page._workspace.setCurrentIndex(1)
    assert page._load_job._workdir == initial[1]
    assert tuple(paths) == initial
    page._on_repo_probed(page._request_id - 1, {"ok": True}, initial[0], "demo")
    assert page._repo_info is None
    host._notify_project_workspaces_changed.side_effect = lambda p: page.on_project_changed(p, initial[0])
    child = tmp_path / "wt"
    child.mkdir()
    page._on_workdir_changed(str(child))
    assert page._workspace.currentData() == str(child)
    assert paths == [initial[0], str(child)]
    page._repo_info = SimpleNamespace(root=initial[1])
    page._on_worktree_deleted(str(child))
    assert tuple(paths) == initial
    host._on_working_dir_changed.assert_not_called()
    host.backend.memory_manager._workdir_repo.set.assert_not_called()


def test_menu_switch_in_nested_additional_repo(qtbot, tmp_path, monkeypatch):
    from plugins.storage_backend.utils import project_operations

    paths, host, _ = _project(tmp_path)
    monkeypatch.setattr(
        project_operations, "active", lambda: SimpleNamespace(project_workdir=host.backend.memory_manager._workdir_repo)
    )
    module = import_module("plugins.worktree-manager.ui.branch_menu")
    repo = paths[1]
    child = os.path.join(repo, ".worktrees", "dev")
    os.makedirs(child)
    paths[1] = child
    info = SimpleNamespace(
        worktrees=[
            SimpleNamespace(path=repo, branch="main", is_main=True),
            SimpleNamespace(path=child, branch="dev", is_main=False),
        ]
    )
    monkeypatch.setattr(module.GitWorktreeDetector, "get_repo_info", lambda path, **k: info if path == child else None)
    menu = module.WorktreeMenu(None, host)
    qtbot.addWidget(menu)
    menu.open()
    assert not menu.new_worktree.isEnabled()
    menu._workspace.setCurrentIndex(1)
    assert menu.new_worktree.isEnabled()
    assert not menu.list.item(0).data(module._CHECK_ROLE)
    assert menu.list.item(1).data(module._CHECK_ROLE)
    menu._choose(menu.list.item(0))
    assert paths[1] == repo
    host._switch_to_worktree.assert_not_called()


def test_workspace_menu_shows_worktree_branch(qtbot, tmp_path, monkeypatch):
    """工作区菜单条目除名称/路径外还显示该工作树当前检出的分支。"""
    paths, host, _ = _project(tmp_path)
    wmod = import_module("plugins.qt_frontend.widgets.workspace_selector")
    monkeypatch.setattr(wmod, "_workspace_branch", lambda path: "feat/x" if path == paths[1] else "main")
    picker = WorkspaceSelector()
    qtbot.addWidget(picker)
    picker.set_paths("demo", paths)
    picker.show()
    picker.showPopup()
    assert picker.popup_visible()
    popup = picker._menu
    qtbot.waitUntil(lambda: "· feat/x" in popup.projects.item(1).text())
    texts = [popup.projects.item(i).text() for i in range(popup.projects.count())]
    assert any(title.startswith(picker.itemText(0) + " · main") and paths[0] in title for title in texts)
    assert any("· feat/x" in title and paths[1] in title for title in texts)
    popup.close()


def test_slow_branch_lookup_preserves_keyboard_choice(qtbot, tmp_path, monkeypatch):
    from threading import Event, current_thread, main_thread

    paths, _, _ = _project(tmp_path)
    wmod = import_module("plugins.qt_frontend.widgets.workspace_selector")
    release = Event()
    threads = []

    def delayed(path):
        threads.append(current_thread())
        release.wait(0.2)
        return "feature"

    monkeypatch.setattr(wmod, "_workspace_branch", delayed)
    picker = WorkspaceSelector()
    qtbot.addWidget(picker)
    picker.set_paths("demo", paths)
    picker.show()
    picker.showPopup()
    menu = picker._menu
    try:
        assert main_thread() not in threads
        qtbot.keyClick(menu.search, Qt.Key.Key_Down)
        assert menu.projects.currentRow() == 1
    finally:
        release.set()
    qtbot.waitUntil(lambda: "· feature" in menu.projects.item(1).text())
    assert menu.projects.currentRow() == 1
    qtbot.keyClick(menu.search, Qt.Key.Key_Return)
    assert picker.currentData() == paths[1]


def test_workspace_motion_reverse_hide_and_reduced(qtbot, tmp_path, monkeypatch):
    from plugins.qt_frontend.utils.design_tokens import Animations

    paths, _, _ = _project(tmp_path)
    picker = WorkspaceSelector()
    qtbot.addWidget(picker)
    picker.set_paths("demo", paths)
    picker.show()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    picker.showPopup()
    arrow = picker._arrow
    arrow.setCurrentTime(arrow.duration() // 3)
    level = picker._open_level
    assert 0 < level < 1
    picker.hidePopup()
    assert picker._open_level == level
    picker.showPopup()
    assert picker._open_level == level
    picker.hide()
    assert picker._open_level == 0 and not arrow.state() and not picker.popup_visible()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    picker.show()
    picker.showPopup()
    assert picker._open_level == 1 and not arrow.state()
    picker.hidePopup()
    assert picker._open_level == 0 and not arrow.state()


def test_workspace_search_while_loading_and_reopen(qtbot, tmp_path, monkeypatch):
    from threading import Event

    paths, _, _ = _project(tmp_path)
    wmod = import_module("plugins.qt_frontend.widgets.workspace_selector")
    release = Event()

    def delayed(path):
        release.wait(1)
        return "feat/focus" if path == paths[1] else "main"

    monkeypatch.setattr(wmod, "_workspace_branch", delayed)
    picker = WorkspaceSelector()
    qtbot.addWidget(picker)
    picker.set_paths("demo", paths)
    picker.show()
    picker.showPopup()
    picker.hidePopup()
    picker.showPopup()
    menu = picker._menu
    try:
        menu.search.setText("feat/focus")
        assert menu.empty.isVisible() and "读取" in menu.empty.text()
    finally:
        release.set()
    qtbot.waitUntil(lambda: menu.projects.currentRow() == 1)
    assert menu.search.text() == "feat/focus" and not menu.empty.isVisible()
    menu.search.setText("no match")
    assert menu.empty.text() == "没有匹配的工作区"
    picker.hidePopup()
