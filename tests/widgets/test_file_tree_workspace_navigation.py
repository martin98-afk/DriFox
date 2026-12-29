"""工作台文件树的跨项目恢复与连续筛选。"""

from importlib import import_module

import pytest
from PyQt5.QtCore import QItemSelection, QItemSelectionModel, Qt, QTimer

cards = import_module("plugins.file-tree.ui.cards")


@pytest.fixture
def tree(qtbot, tmp_path):
    card = cards.FileTreeCard()
    qtbot.addWidget(card)
    root = str(tmp_path)
    card._context_provider = lambda: {"workspace_paths": [root], "project_root": root, "is_dark": False}
    card._apply_latest_theme()
    card._first_show_done = True
    card.resize(410, 450)
    card.show()
    yield card
    card._watcher.clear()
    card._cleanup_worker()


def test_unbound_workspace_follows_active_session_and_current_capabilities(tree, qtbot):
    opened = []
    context = {
        "project_name": "草稿",
        "project_root": "",
        "capabilities": {"project.workspace_dialog": lambda _: pytest.fail("不应调用上一会话的入口")},
    }
    tree.set_context({**context, "context_provider": lambda: context})
    assert tree._setup_workspace.isVisible()
    assert not tree._search_btn.isEnabled() and not tree._folder_btn.isEnabled()
    assert not tree._new_file.isVisible() and not tree._new_folder.isVisible()
    assert "选择文件夹" in tree._placeholder.text()
    context["capabilities"] = {"project.workspace_dialog": lambda project: opened.append(project) is None}
    qtbot.mouseClick(tree._setup_workspace, Qt.LeftButton)
    assert opened == ["草稿"]
    context["is_temp_scope"] = True
    tree.refresh_data()
    assert not tree._setup_workspace.isVisible()
    assert "切换到项目对话" in tree._placeholder.text()
    context.update(is_temp_scope=False, capabilities={})
    tree.refresh_data()
    assert not tree._setup_workspace.isVisible()
    assert "编辑项目" in tree._placeholder.text()


def _entries(root, count, directory=False):
    return [cards._DirEntry(f"item{i:05}", str(root / f"item{i:05}"), directory) for i in range(count)]


@pytest.mark.parametrize("directory", [True, False])
def test_refresh_and_snapshot_skip_unexpanded_rows(tree, tmp_path, monkeypatch, directory):
    entries = _entries(tmp_path, 2000, directory)
    tree._apply_root_entries(str(tmp_path), entries)
    model = tree._source_model
    view = tree._tree_view
    expected = []
    if directory:
        view.setAnimated(False)
        branch = entries[-1].path
        children = _entries(tmp_path / entries[-1].name, 4)
        model.populate_children(branch, children)
        view.expand(tree._proxy_model.index(len(entries) - 1, 0))
        expected = [model.rename_node(branch, "updated")]
    calls = []
    original = model.index

    def counted(*args):
        calls.append(args[0])
        return original(*args)

    monkeypatch.setattr(model, "index", counted)
    tree._rebuild_watcher_paths()
    assert tree._snapshot_view_state()["expanded"] == expected
    assert len(calls) < 20


def test_switch_restores_all_surviving_selections_once(tree, tmp_path):
    entries = _entries(tmp_path, 1100)
    tree._apply_root_entries(str(tmp_path), entries)
    model = tree._proxy_model
    sm = tree._tree_view.selectionModel()
    selection = QItemSelection(model.index(1, 0), model.index(999, 0))
    selection.select(model.index(1002, 0), model.index(1002, 0))
    sm.select(selection, QItemSelectionModel.ClearAndSelect)
    other = tmp_path / "other"
    tree._apply_root_entries(str(other), _entries(other, 2))
    changes = []
    sm.selectionChanged.connect(lambda *_: changes.append(len(sm.selection())))
    tree._apply_root_entries(str(tmp_path), entries[:500] + entries[501:])
    assert changes == [2]
    selected = set(tree._tree_view.selected_source_paths())
    assert selected == {e.path for e in entries[1:500] + entries[501:1000] + [entries[1002]]}
    assert tree._tree_view.currentIndex().data() == entries[1].name


def test_switch_cancels_stale_scroll_and_reuses_timer(tree, tmp_path, qapp):
    tree._apply_root_entries(str(tmp_path), _entries(tmp_path, 300))
    qapp.processEvents()
    bar = tree._tree_view.verticalScrollBar()
    assert bar.maximum() >= 80

    def timer_count():
        return sum(isinstance(c, QTimer) for c in tree.children())

    initial = timer_count()
    for scroll in range(10, 25):
        tree._restore_view_state({"scroll": scroll})
        qapp.processEvents()
        assert bar.value() == scroll
    assert timer_count() <= initial + 1
    tree._restore_view_state({"scroll": 80})
    other = tmp_path / "other"
    tree._apply_root_entries(str(other), _entries(other, 300))
    qapp.processEvents()
    assert bar.value() == 0


def test_search_keeps_first_row_still_and_button_in_sync(tree, tmp_path, qtbot, qapp):
    tree._apply_root_entries(str(tmp_path), _entries(tmp_path, 100))
    qtbot.mouseClick(tree._search_btn, Qt.LeftButton)
    qapp.processEvents()
    view = tree._tree_view
    top = view.mapTo(tree, view.rect().topLeft()).y()
    for text in ("i", "item0", "", "item"):
        tree._search_edit.setText(text)
        tree._search_timer.stop()
        qapp.processEvents()
        assert view.mapTo(tree, view.rect().topLeft()).y() == top
        assert tree._search_btn.isChecked()
        assert tree._search_hint.isVisible()
    qtbot.keyClick(tree._search_edit, Qt.Key_Escape)
    assert not tree._search_btn.isChecked() and tree._search_bar.isHidden()


@pytest.mark.parametrize("motion", [True, False])
def test_restore_expands_without_animating_and_keeps_manual_preference(tree, tmp_path, monkeypatch, motion):
    branch = tmp_path / "folder"
    entries = [cards._DirEntry(branch.name, str(branch), True)] + _entries(tmp_path, 3)
    tree._apply_root_entries(str(tmp_path), entries)
    children = _entries(branch, 4)
    tree._source_model.populate_children(str(branch), children)
    view = tree._tree_view
    view.setAnimated(motion)
    expand = view.expand
    animated = []

    def record(index):
        animated.append(view.isAnimated())
        expand(index)

    monkeypatch.setattr(view, "expand", record)
    paths = [children[0].path, children[1].path, entries[2].path, entries[3].path]
    tree._restore_view_state({"expanded": [str(branch)], "selected": paths})
    assert animated == [False]
    assert view.isAnimated() == motion
    assert tree._snapshot_view_state()["selected"] == paths
    assert set(view.selected_source_paths()) == set(paths)


def test_filtered_snapshot_only_contains_matches(tree, tmp_path):
    entries = _entries(tmp_path, 40)
    tree._apply_root_entries(str(tmp_path), entries)
    tree._open_search()
    tree._search_edit.setText("2")
    tree._search_timer.stop()
    tree._tree_view.selectAll()
    state = tree._snapshot_view_state()
    assert state["selected"] == [entry.path for entry in entries if "2" in entry.name]


def test_restore_never_selects_added_files_between_previously_adjacent_rows(tree, tmp_path):
    entries = _entries(tmp_path, 6)
    tree._apply_root_entries(str(tmp_path), entries)
    paths = [entry.path for entry in entries if entry != entries[3]]
    tree._restore_view_state({"selected": paths})
    assert tree._tree_view.selected_source_paths() == paths
    tree._open_search()
    tree._search_edit.setText("3")
    tree._search_timer.stop()
    tree._restore_view_state({"selected": [e.path for e in entries]})
    assert tree._tree_view.selected_source_paths() == [entries[3].path]
