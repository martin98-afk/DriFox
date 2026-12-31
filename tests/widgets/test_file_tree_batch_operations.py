"""文件树批量操作兼顾磁盘真实结果、模型持久索引和未完成的剪切。"""

import errno
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from weakref import ref

import pytest
from PyQt5.QtCore import QPersistentModelIndex, Qt
from PyQt5.QtWidgets import QMessageBox

cards = import_module("plugins.file-tree.ui.cards")
scanner = import_module("plugins.file-tree.ui.scanner")


@pytest.fixture
def tree(tmp_path, qtbot):
    source = tmp_path / "source"
    source.mkdir()
    for name in "abcdefgh":
        (source / name).write_bytes(name.encode())
    (tmp_path / "保留.txt").touch()
    card = cards.FileTreeCard()
    qtbot.addWidget(card)
    card._project_root = card._tree_view.project_root = str(tmp_path)
    card._first_show_done = True
    card._apply_root_entries(str(tmp_path), scanner.scan_directory(str(tmp_path)))
    card._source_model.populate_children(str(source), scanner.scan_directory(str(source)))
    yield card
    card._watcher.clear()
    card._cleanup_worker()


@pytest.mark.parametrize("cut", [False, True])
def test_paste_applies_one_refresh_and_preserves_surviving_indexes(tree, tmp_path, monkeypatch, cut):
    source = tmp_path / "source"
    model = tree._source_model
    kept = QPersistentModelIndex(model.index(1, 0))
    sibling = QPersistentModelIndex(model.index(4, 0, model.index(0, 0)))
    changes, scans = [], []
    model.rowsRemoved.connect(lambda idx, first, last: changes.append((idx.data(), first, last)))
    refresh = tree._refresh_dir_in_model

    def record(path):
        scans.append(path)
        refresh(path)

    monkeypatch.setattr(tree, "_refresh_dir_in_model", record)
    paths = [(str(source / name), cut) for name in "dfbcg"]
    tree._clipboard = paths.copy()
    tree.paste_from_clipboard()
    assert scans == [str(tmp_path)]
    assert changes == ([("source", 5, 6), ("source", 1, 3)] if cut else [])
    assert kept.data() == "保留.txt" and kept.row() == 6
    assert sibling.data() == "e" and sibling.row() == (1 if cut else 4)
    assert [n.name for n in model._root_entries] == ["source", *"bcdfg", "保留.txt"]
    assert tree._clipboard == ([] if cut else paths)
    for name in "dfbcg":
        assert (tmp_path / name).read_bytes() == name.encode()
        assert (source / name).exists() != cut
        assert (model.find_node(str(source / name)) is None) == cut


def test_cut_keeps_declined_and_failed_entries_for_retry(tree, tmp_path, monkeypatch):
    (tmp_path / "a").write_bytes(b"old")
    source = tmp_path / "source"
    pending = [(str(source / name), True) for name in "abc"]
    tree._clipboard = pending.copy()
    move = cards.shutil.move

    def reject_one(src, dst):
        if src == str(source / "c"):
            raise PermissionError("test")
        return move(src, dst)

    with monkeypatch.context() as patch:
        patch.setattr(cards, "_styled_message_box", lambda *a, **kw: QMessageBox.No)
        patch.setattr(cards.shutil, "move", reject_one)
        tree.paste_from_clipboard()
    assert tree._clipboard == pending[::2]
    assert (tmp_path / "a").read_bytes() == b"old"
    assert (tmp_path / "b").read_bytes() == b"b"
    assert not (tmp_path / "c").exists()
    assert tree._source_model.find_node(str(source / "b")) is None
    monkeypatch.setattr(cards, "_styled_message_box", lambda *a, **kw: QMessageBox.Yes)
    tree.paste_from_clipboard()
    assert not tree._clipboard
    assert [(tmp_path / name).read_bytes() for name in "abc"] == [b"a", b"b", b"c"]


@pytest.mark.parametrize("move", [False, True])
def test_folder_cannot_be_pasted_into_its_descendant(tree, tmp_path, monkeypatch, move):
    source = tmp_path / "source"
    child = source / "child"
    child.mkdir()
    tree._source_model.refresh_children(str(source), scanner.scan_directory(str(source)))
    tree._tree_view.setCurrentIndex(tree._proxy_model.index(0, 0, tree._proxy_model.index(0, 0)))
    assert tree._tree_view.currentIndex().data() == "child"
    attempts = []
    monkeypatch.setattr(cards, "_styled_message_box", lambda *a, **kw: QMessageBox.Yes)
    monkeypatch.setattr(cards.shutil, "copytree", lambda *a: attempts.append(a))
    monkeypatch.setattr(cards.shutil, "move", lambda *a: attempts.append(a))
    tree._clipboard = [(str(source), move)]
    tree.paste_from_clipboard()
    tree._on_copy_drop_requested([str(source)], str(child))
    assert not attempts and not (child / "source").exists()
    assert tree._clipboard == [(str(source), move)]


def test_cut_does_not_replace_an_ancestor_with_its_own_child(tree, tmp_path, monkeypatch):
    nested = tmp_path / "source" / "source"
    nested.write_bytes(b"keep")
    attempts = []
    monkeypatch.setattr(cards, "_styled_message_box", lambda *a, **kw: QMessageBox.Yes)
    monkeypatch.setattr(cards.shutil, "rmtree", attempts.append)
    monkeypatch.setattr(cards.shutil, "move", lambda *a: attempts.append(a))
    tree._clipboard = [(str(nested), True)]
    tree.paste_from_clipboard()
    assert not attempts and nested.read_bytes() == b"keep"
    assert tree._clipboard == [(str(nested), True)]


@pytest.mark.parametrize("operation", ["move", "delete"])
def test_batch_across_folders_updates_only_completed_nodes(tree, tmp_path, monkeypatch, operation):
    model = tree._source_model
    source = tmp_path / "source"
    selected = [str(source / name) for name in "bac"] + [str(tmp_path / "保留.txt")]
    monkeypatch.setattr(cards, "_styled_message_box", lambda *a, **kw: QMessageBox.Yes)
    changes = []
    model.rowsRemoved.connect(lambda idx, first, last: changes.append((idx.data(), first, last)))
    if operation == "move":
        dest = tmp_path / "dest"
        dest.mkdir()
        (dest / "c").write_bytes(b"old")
        tree._on_move_requested(selected, str(dest))
        assert (dest / "c").read_bytes() == b"old"
        assert model.find_node(str(source / "c")) is not None
        assert (dest / "a").read_bytes() == b"a" and (dest / "保留.txt").exists()
    else:
        tree._on_delete_requested(selected)
        assert not (source / "c").exists()
        assert model.find_node(str(source / "c")) is None
    assert set(changes) == {("source", 0, 1 if operation == "move" else 2), (None, 1, 1)}
    for path in (selected[0], selected[1], selected[3]):
        assert model.find_node(path) is None


@pytest.mark.parametrize("directory", [False, True])
def test_failed_overwrite_restores_original_and_retry_succeeds(tree, tmp_path, monkeypatch, directory):
    old = tmp_path / "a"
    new = tmp_path / "source" / "a"
    if directory:
        old.mkdir()
        (old / "previous").write_bytes(b"old")
    else:
        old.write_bytes(b"old")
    monkeypatch.setattr(cards, "_styled_message_box", lambda *a, **kw: QMessageBox.Yes)

    def interrupted(*args):
        raise OSError("test")

    tree._clipboard = [(str(new), True)]
    with monkeypatch.context() as patch:
        patch.setattr(cards.shutil, "move", interrupted)
        tree.paste_from_clipboard()
    assert tree._clipboard == [(str(new), True)]
    assert (old / "previous" if directory else old).read_bytes() == b"old"
    assert new.read_bytes() == b"a"
    assert not list(tmp_path.glob(".drifox-move-*"))
    tree.paste_from_clipboard()
    assert not tree._clipboard and not new.exists()
    assert old.read_bytes() == b"a" and not list(tmp_path.glob(".drifox-move-*"))


def test_paste_keeps_copy_suffix_and_target_selection(tree, tmp_path):
    source = tmp_path / "source"
    tree._clipboard = [(str(tmp_path / "保留.txt"), False)]
    tree._tree_view.setCurrentIndex(tree._proxy_model.index(0, 0))
    tree.paste_from_clipboard()
    tree.paste_from_clipboard()
    assert (source / "保留.txt").exists()
    assert (source / "保留 (1).txt").exists()
    assert tree._source_model.find_node(str(source / "保留 (1).txt"))
    assert tree._tree_view.currentIndex().data() == "source"


def test_delete_invalidates_search_without_waiting_for_watcher(tree, tmp_path, monkeypatch):
    monkeypatch.setattr(cards, "_styled_message_box", lambda *a, **kw: QMessageBox.Yes)
    tree._open_search()
    tree._search_edit.setText("保留")
    tree._accept_name_index(scanner.build_name_index(str(tmp_path)))
    target = str(tmp_path / "保留.txt")
    assert tree._search_hits == [target]
    tree._on_delete_requested([target])
    assert not tree._search_hits and tree._name_index is None
    assert tree._proxy_model.rowCount() == 0


def test_model_batch_removing_parent_and_descendants_only_forgets_once(tree, tmp_path):
    model = tree._source_model
    folder = str(tmp_path / "source")
    file = str(tmp_path / "source" / "a")
    survivor = QPersistentModelIndex(model.index(1, 0))
    removed = QPersistentModelIndex(model.index(0, 0, model.index(0, 0)))
    model.remove_nodes([folder, file, file, str(tmp_path / "absent")])
    assert not removed.isValid()
    assert survivor.row() == 0 and survivor.data() == "保留.txt"
    assert model.rowCount() == 1 and model._directory_count == 0
    assert set(model._by_path) == {str(tmp_path / "保留.txt")}


def test_mixed_directory_layout_avoids_per_file_source_mapping(tree, tmp_path, monkeypatch):
    model = tree._source_model
    proxy = tree._proxy_model
    entries = [cards._DirEntry(f"log{i}.txt", str(tmp_path / f"log{i}.txt"), False) for i in range(500)]
    folder = cards._DirEntry("source", str(tmp_path / "source"), True)
    model.set_project(str(tmp_path), [folder, *entries])
    assert proxy.rowCount() == 501
    calls = []
    index = model.index

    def counted(*args):
        calls.append(args[0])
        return index(*args)

    monkeypatch.setattr(model, "index", counted)
    for row in range(1, proxy.rowCount()):
        assert proxy.index(row, 0).flags() & Qt.ItemFlag.ItemNeverHasChildren
    assert len(calls) < 10
    assert proxy.index(0, 0).flags() & Qt.ItemFlag.ItemIsDropEnabled

    # 排序代理和非扫描来源的乱序节点允许目录排在文件之后。
    proxy.sort(0, Qt.SortOrder.AscendingOrder)
    assert proxy.index(500, 0).data() == folder.name
    assert proxy.index(500, 0).flags() & Qt.ItemFlag.ItemIsDropEnabled
    proxy.sort(-1)
    model.set_project(str(tmp_path), [*entries, folder])
    assert proxy.index(500, 0).flags() & Qt.ItemFlag.ItemIsDropEnabled


def test_cut_missing_source_does_not_offer_to_replace_existing_file(tree, tmp_path, monkeypatch):
    original = tmp_path / "lost"
    original.write_bytes(b"keep")
    dialogs = []
    monkeypatch.setattr(cards, "_styled_message_box", lambda *a, **kw: dialogs.append(a))
    tree._clipboard = [(str(tmp_path / "source" / "lost"), True)]
    tree.paste_from_clipboard()
    assert not dialogs and original.read_bytes() == b"keep"


@pytest.mark.parametrize("switch", [True, False])
def test_unloaded_subtree_releases_names_without_a_gc_cycle(tree, tmp_path, switch):
    class LeafName(str):
        pass

    model = tree._source_model
    folder = tmp_path / "source"
    leaf = LeafName("tracked.txt")
    marker = ref(leaf)
    model.populate_children(str(folder), [cards._DirEntry(leaf, str(folder / leaf), False)])
    del leaf
    assert marker() is not None
    if switch:
        model.set_project(str(tmp_path / "other"), [])
    else:
        model.refresh_root([])
    assert marker() is None


def test_deep_index_resolves_only_the_requested_row_and_rejects_stale_nodes(tree, tmp_path, monkeypatch):
    folder = tmp_path / "source"
    model = tree._source_model
    for i in range(32):
        child = folder / f"d{i}"
        model.populate_children(str(folder), [cards._DirEntry(child.name, str(child), True)])
        folder = child
    leaf = model.find_node(str(folder))
    calls = []
    find = model._find_row_in_list

    def counted(rows, node):
        calls.append(node.name)
        return find(rows, node)

    monkeypatch.setattr(model, "_find_row_in_list", counted)
    index = model._index_for_node(leaf)
    assert index.data() == "d31" and index.parent().data() == "d30"
    assert calls == ["d31", "d30"]
    model.set_project(str(tmp_path), scanner.scan_directory(str(tmp_path)))
    assert not model._index_for_node(leaf).isValid()


@pytest.mark.parametrize("drop", [False, True])
def test_copy_with_same_name_keeps_original_and_uses_next_free_name(tree, tmp_path, monkeypatch, drop):
    target = tmp_path / "a"
    target.write_bytes(b"old")
    (tmp_path / "a (1)").write_bytes(b"one")
    if drop:
        monkeypatch.setattr(cards, "_styled_message_box", lambda *a, **kw: QMessageBox.Yes)
        tree._on_copy_drop_requested([str(tmp_path / "source" / "a")], str(tmp_path))
    else:
        tree._clipboard = [(str(target), False)]
        tree.paste_from_clipboard()
    assert target.read_bytes() == b"old"
    assert (tmp_path / "a (1)").read_bytes() == b"one"
    assert (tmp_path / "a (2)").read_bytes() == (b"a" if drop else b"old")
    assert tree._source_model.find_node(str(tmp_path / "a (2)")) is not None


@pytest.mark.parametrize("whole_root", [True, False])
def test_recreated_directory_is_not_blocked_by_prior_scan_failure(tree, tmp_path, whole_root):
    model = tree._source_model
    folder = str(tmp_path / "source")
    model.mark_failed(folder)
    if whole_root:
        model.refresh_root([])
    else:
        model.remove_node(folder)
    model.refresh_root(scanner.scan_directory(str(tmp_path)))
    assert not model.node_is_failed(folder)
    assert model.canFetchMore(model.index(0, 0))


def test_detached_tree_does_not_paste_into_workspace_by_default(tree, tmp_path, monkeypatch):
    item = tmp_path / "source" / "b"
    tree._clipboard = [(str(item), True)]
    monkeypatch.setattr(tree._tree_view, "selectionModel", lambda: None)
    tree.paste_from_clipboard()
    assert tree._clipboard == [(str(item), True)]
    assert item.exists() and not (tmp_path / "b").exists()


def _overwrite_pair(tree, root, *, new_dir=False, old_dir=False):
    src = root / "source" / "entry"
    dst = root / "entry"
    model = tree._source_model
    for path, directory, data in ((src, new_dir, b"new"), (dst, old_dir, b"old")):
        if directory:
            path.mkdir()
            (path / data.decode()).write_bytes(data)
        else:
            path.write_bytes(data)
    model.refresh_root(scanner.scan_directory(str(root)))
    model.refresh_children(str(src.parent), scanner.scan_directory(str(src.parent)))
    for path in (src, dst):
        if path.is_dir():
            model.populate_children(str(path), scanner.scan_directory(str(path)))
    tree._clipboard = [(str(src), True)]
    return src, dst


@pytest.mark.parametrize("new_dir,old_dir", [(True, True), (True, False), (False, True), (False, False)])
def test_partial_move_never_replaces_existing_target(tree, tmp_path, monkeypatch, new_dir, old_dir):
    src, dst = _overwrite_pair(tree, tmp_path, new_dir=new_dir, old_dir=old_dir)
    attempts = []

    def interrupted(source, target):
        attempts.append(target)
        path = Path(target)
        if Path(source).is_dir():
            path.mkdir()
            path = path / "partial"
        path.write_bytes(b"incomplete")
        raise OSError("no space")

    monkeypatch.setattr(cards, "_styled_message_box", lambda *a, **kw: QMessageBox.Yes)
    monkeypatch.setattr(cards.shutil, "move", interrupted)
    tree.paste_from_clipboard()
    assert (dst / "old" if old_dir else dst).read_bytes() == b"old"
    assert (src / "new" if new_dir else src).read_bytes() == b"new"
    assert attempts and str(dst) not in attempts
    assert tree._clipboard == [(str(src), True)]
    assert not list(tmp_path.rglob(".drifox-move-*"))


def test_cross_volume_copy_failure_keeps_both_trees(tree, tmp_path, monkeypatch):
    src, dst = _overwrite_pair(tree, tmp_path, new_dir=True, old_dir=True)
    rename = cards.os.rename
    copies = []

    def cross_device(source, target):
        if Path(source) == src:
            raise OSError(errno.EXDEV, "different device")
        return rename(source, target)

    def interrupted(source, target, **kwargs):
        copies.append(source)
        Path(target).mkdir()
        (Path(target) / "partial").touch()
        raise OSError("no space")

    monkeypatch.setattr(cards, "_styled_message_box", lambda *a, **kw: QMessageBox.Yes)
    monkeypatch.setattr(cards.os, "rename", cross_device)
    monkeypatch.setattr(cards.shutil, "copytree", interrupted)
    tree.paste_from_clipboard()
    assert copies == [str(src)]
    assert (src / "new").read_bytes() == b"new" and (dst / "old").read_bytes() == b"old"
    assert tree._clipboard == [(str(src), True)] and not list(tmp_path.rglob(".drifox-move-*"))


@pytest.mark.parametrize("change", ["edit", "replace", "delete", "source"])
def test_overwrite_prompt_checks_versions_and_stops_batch(tree, tmp_path, monkeypatch, change):
    src, dst = _overwrite_pair(tree, tmp_path)
    pending = [(str(src), True), (str(src.parent / "b"), True)]
    tree._clipboard = pending.copy()

    def confirm(*args, **kwargs):
        if args[2] == "确认覆盖":
            if change == "replace":
                other = tmp_path / "other"
                other.write_bytes(b"xyz")
                other.replace(dst)
            elif change == "delete":
                dst.unlink()
            else:
                (src if change == "source" else dst).write_bytes(b"edited")
        return QMessageBox.Yes

    monkeypatch.setattr(cards, "_styled_message_box", confirm)
    tree.paste_from_clipboard()
    assert src.read_bytes() == (b"edited" if change == "source" else b"new")
    if change == "delete":
        assert not dst.exists()
    else:
        assert dst.read_bytes() == {"edit": b"edited", "replace": b"xyz", "source": b"old"}[change]
    assert tree._clipboard == pending and not (tmp_path / "b").exists()


@pytest.mark.parametrize("fail", ["late_edit", "publish"])
def test_interrupted_publication_restores_source(tree, tmp_path, monkeypatch, fail):
    src, dst = _overwrite_pair(tree, tmp_path)
    move, replace = cards.shutil.move, cards.os.replace

    def stage(source, target):
        result = move(source, target)
        if fail == "late_edit":
            dst.write_bytes(b"edited")
        return result

    def commit(source, target):
        if Path(target) == dst and Path(source).read_bytes() == b"new":
            raise PermissionError("locked")
        return replace(source, target)

    monkeypatch.setattr(cards, "_styled_message_box", lambda *a, **kw: QMessageBox.Yes)
    monkeypatch.setattr(cards.shutil, "move", stage)
    monkeypatch.setattr(cards.os, "replace", commit)
    tree.paste_from_clipboard()
    assert src.read_bytes() == b"new"
    assert dst.read_bytes() == (b"edited" if fail == "late_edit" else b"old")
    assert tree._clipboard == [(str(src), True)] and not list(tmp_path.rglob(".drifox-move-*"))


def test_overwrite_expanded_folder_drops_old_children_and_keeps_parent(tree, tmp_path, monkeypatch):
    src, dst = _overwrite_pair(tree, tmp_path, new_dir=True, old_dir=True)
    model = tree._source_model
    index = model._index_for_node(model.find_node(str(dst)))
    old = QPersistentModelIndex(model.index(0, 0, index))
    tree._expand_immediately(tree._proxy_model.mapFromSource(index))
    monkeypatch.setattr(cards, "_styled_message_box", lambda *a, **kw: QMessageBox.Yes)
    tree.paste_from_clipboard()
    assert not src.exists() and (dst / "new").read_bytes() == b"new"
    assert not old.isValid() and not model.find_node(str(dst / "old"))
    assert model.find_node(str(dst / "new")) and not model.find_node(str(src / "new"))
    index = model._index_for_node(model.find_node(str(dst)))
    assert tree._tree_view.isExpanded(tree._proxy_model.mapFromSource(index))
    assert not tree._clipboard


@pytest.mark.parametrize("directory", [True, False])
@pytest.mark.parametrize("failure", ["copy", "publish", None])
def test_cross_device_staging_keeps_source_until_ready(tree, tmp_path, monkeypatch, directory, failure):
    src, dst = _overwrite_pair(tree, tmp_path, new_dir=directory, old_dir=not directory)
    source_data = src / "new" if directory else src
    target_data = dst if directory else dst / "old"
    original_stat, replace = cards.os.stat, cards.os.replace
    copy_name = "copytree" if directory else "copy2"
    copy = getattr(cards.shutil, copy_name)
    observations = []

    def other_volume(path, *args, **kwargs):
        info = original_stat(path, *args, **kwargs)
        if isinstance(path, str) and Path(path).name.startswith(".drifox-move-"):
            return cards.os.stat_result((*info[:2], info.st_dev + 1, *info[3:]))
        return info

    def stage(source, target, **kwargs):
        observations.append((source_data.read_bytes(), target_data.read_bytes()))
        if failure == "copy":
            partial = Path(target)
            if directory:
                partial.mkdir()
                partial = partial / "partial"
            partial.write_bytes(b"incomplete")
            raise OSError("no space")
        return copy(source, target, **kwargs)

    def publish(source, target):
        if failure == "publish" and Path(source).name == "new":
            raise PermissionError("locked")
        return replace(source, target)

    monkeypatch.setattr(cards, "_styled_message_box", lambda *a, **kw: QMessageBox.Yes)
    monkeypatch.setattr(cards.os, "stat", other_volume)
    monkeypatch.setattr(cards.shutil, copy_name, stage)
    monkeypatch.setattr(cards.os, "replace", publish)
    tree.paste_from_clipboard()
    assert observations == [(b"new", b"old")]
    if failure:
        assert source_data.read_bytes() == b"new" and target_data.read_bytes() == b"old"
        assert tree._clipboard == [(str(src), True)]
    else:
        assert not src.exists() and not tree._clipboard
        assert (dst / "new" if directory else dst).read_bytes() == b"new"
    assert not list(tmp_path.rglob(".drifox-move-*"))


def test_failed_rollback_keeps_and_reports_both_recovery_paths(tree, tmp_path, monkeypatch):
    src, _ = _overwrite_pair(tree, tmp_path)
    notices = []

    def locked(*args):
        raise PermissionError("locked")

    monkeypatch.setattr(cards, "_styled_message_box", lambda *a, **kw: QMessageBox.Yes)
    monkeypatch.setattr(cards.os, "replace", locked)
    monkeypatch.setattr(tree, "_notify", lambda message, **kw: notices.append(message))
    tree.paste_from_clipboard()
    (folder,) = tmp_path.glob(".drifox-move-*")
    assert (folder / "new").read_bytes() == b"new" and (folder / "old").read_bytes() == b"old"
    assert len(notices) == 1 and all(str(folder / name) in notices[0] for name in ("new", "old"))
    assert tree._clipboard == [(str(src), True)]


def test_late_scan_cannot_put_old_subtree_back_after_overwrite(tree, tmp_path, monkeypatch):
    src, dst = _overwrite_pair(tree, tmp_path, new_dir=True, old_dir=True)
    for folder, name in ((src, "current"), (dst, "stale")):
        (folder / "shared").mkdir()
        (folder / "shared" / name).touch()
    path = str(dst)
    key = cards.os.path.normcase(cards.os.path.normpath(path))
    old_scan = scanner.scan_directory(path)
    model = tree._source_model
    model.populate_children(path, old_scan)
    nested = str(dst / "shared")
    model.populate_children(nested, scanner.scan_directory(nested))
    tree._live_expanded.update((path, nested))
    monkeypatch.setattr(cards, "_styled_message_box", lambda *a, **kw: QMessageBox.Yes)
    tree._current_scan_target = path
    tree._current_dispatch = (tree._scan_gen, key, path, lambda rows: model.populate_children(path, rows))
    tree._scan_queued.add(key)
    model.mark_loading(path)
    tree._worker_thread = SimpleNamespace(quit=lambda: None)
    try:
        tree.paste_from_clipboard()
        tree._on_scan_finished(old_scan)
    finally:
        tree._worker_thread = None
    assert model.find_node(str(dst / "new")) and not model.find_node(str(dst / "old"))
    assert not model.find_node(str(dst / "shared" / "stale")) and not model.find_node(nested).loaded
    assert not model.node_is_loading(path) and key not in tree._scan_queued
    assert path in tree._live_expanded and nested not in tree._live_expanded


def test_previous_directory_scan_cannot_attach_children_to_replacement_file(tree, tmp_path, monkeypatch):
    _, dst = _overwrite_pair(tree, tmp_path, old_dir=True)
    stale = scanner.scan_directory(str(dst))
    monkeypatch.setattr(cards, "_styled_message_box", lambda *a, **kw: QMessageBox.Yes)
    tree.paste_from_clipboard()
    model = tree._source_model
    assert not model.find_node(str(dst)).is_dir
    assert not model.populate_children(str(dst), stale)
    assert not model.find_node(str(dst / "old"))
