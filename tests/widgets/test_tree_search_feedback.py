"""真实目录、异步扫描及菜单状态切换。"""

import os
from importlib import import_module
from threading import Event, current_thread, main_thread

import pytest
from PyQt5 import sip
from PyQt5.QtCore import QPersistentModelIndex

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.project_tray import ProjectTray, _ProjectMenu

cards = import_module("plugins.file-tree.ui.cards")
scanner = import_module("plugins.file-tree.ui.scanner")
watcher = import_module("plugins.file-tree.ui.watcher")


@pytest.mark.parametrize("qt_fallback", [False, True])
def test_watch_batch_notify_clear_reopen(qtbot, tmp_path, qt_fallback, monkeypatch):
    if qt_fallback:

        def unavailable(parent):
            raise OSError("no kqueue")

        monkeypatch.setattr(watcher, "_DirectoryEvents", unavailable)
    root = str(tmp_path)
    child = tmp_path / "sub"
    child.mkdir()
    w = watcher._DirWatcher()
    w.set_root(root)
    changes = []
    w.dir_changed.connect(changes.append)
    try:
        w.add_path(root)
        w.schedule_path(str(child))
        w.remove_path(str(child))
        qtbot.waitUntil(lambda: w.active_paths == (root,) and not w._batch.isActive())
        (tmp_path / "first").touch()
        qtbot.waitUntil(lambda: changes == [root], timeout=3000)
        old = w._worker.thread()
        paths = getattr(w._worker.watcher, "_paths", None)
        if paths is not None:
            assert root in paths
        w.clear()
        w.add_path(str(child))
        qtbot.waitUntil(lambda: old not in watcher._THREADS and w.active_paths == (str(child),))
        if paths is not None:
            assert not paths
        (tmp_path / "second").touch()
        (child / "third").touch()
        qtbot.waitUntil(lambda: len(changes) >= 2, timeout=3000)
        assert changes == [root, str(child)]
        (child / "third").unlink()
        qtbot.waitUntil(lambda: changes == [root, str(child), str(child)], timeout=3000)
    finally:
        w.clear()


@pytest.mark.parametrize("action", ["replace", "clear", "dispose"])
def test_interrupt_disk_search(qtbot, tmp_path, monkeypatch, action):
    for folder, name in (("one", "apple"), ("two", "berry")):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / name).touch()
    root = str(tmp_path)
    index = scanner.build_name_index(root)
    card = cards.FileTreeCard()
    if action != "dispose":
        qtbot.addWidget(card)
    card._project_root = root
    card._tree_view.project_root = root
    card._source_model.set_project(root, scanner.scan_directory(root))
    card._first_show_done = True
    card._stack.setCurrentWidget(card._scroll_area)
    card.show()
    card._open_search()
    entered, resume = Event(), Event()
    scan = cards._TreeScanner.scan
    threads = []

    def delayed(self):
        threads.append(current_thread())
        entered.set()
        resume.wait(3)
        scan(self)

    def query(text):
        card._search_edit.setText(text)
        card._search_timer.stop()
        card._apply_tree_search(scanner.match_name_index(index, text))

    monkeypatch.setattr(cards._TreeScanner, "scan", delayed)
    try:
        query("apple")
        qtbot.waitUntil(entered.is_set)
        job = id(card._worker_thread)
        assert job in cards._SCAN_JOBS and main_thread() not in threads
        if action == "dispose":
            card.deleteLater()
            qtbot.waitUntil(lambda: sip.isdeleted(card))
            assert job in cards._SCAN_JOBS
        elif action == "replace":
            query("berry")
        else:
            card._close_search()
    finally:
        resume.set()
    qtbot.waitUntil(lambda: job not in cards._SCAN_JOBS)
    if action == "dispose":
        return
    if action == "replace":
        qtbot.waitUntil(lambda: card._live_expanded == {str(tmp_path / "two")})
        assert card._proxy_model.rowCount() == 1
        assert card._proxy_model.index(0, 0).data() == "two"
        assert card._search_edit.accessibleDescription() == "匹配 1 项"
    else:
        assert not card._live_expanded and not card._search_dirs
        assert card._proxy_model.rowCount() == 2
        assert not card._search_edit._count


def test_bulk_refresh_preserves_index_and_sort(qapp):
    model = cards.FileTreeModel()

    def files(names):
        return [cards._DirEntry(name, "/data/" + name, False) for name in names]

    model.set_project("/data", files("abcdeghj"))
    kept = QPersistentModelIndex(model.index(4, 0))
    model.refresh_root(files("kjfed12"))
    assert [model.index(i, 0).data() for i in range(model.rowCount())] == list("12defjk")
    assert kept.isValid() and kept.row() == 3 and kept.data() == "e"


def test_tree_refresh_middle_keeps_sibling_anchors_and_types(qapp, tmp_path):
    model = cards.FileTreeModel()

    def files(*names, folder=tmp_path):
        return [cards._DirEntry(name, str(folder / name), name.startswith("dir")) for name in names]

    entries = files("dir1", "dir2", "a", "b", "c")
    model.set_project(str(tmp_path), entries)
    model.populate_children(entries[0].path, files("inside", folder=tmp_path / "dir1"))
    model.populate_children(entries[1].path, files("removed", folder=tmp_path / "dir2"))
    child = QPersistentModelIndex(model.index(0, 0, model.index(0, 0)))
    removed = QPersistentModelIndex(model.index(0, 0, model.index(1, 0)))
    last = QPersistentModelIndex(model.index(4, 0))
    changes = []
    model.rowsInserted.connect(lambda parent, start, end: changes.append(("add", start, end)))
    model.rowsRemoved.connect(lambda parent, start, end: changes.append(("drop", start, end)))
    # 首尾不变，文件夹被同名文件替换，右侧兄弟的持久索引需要平移。
    replacement = cards._DirEntry("dir2", entries[1].path, False)
    model.refresh_root(files("dir1", "a", "b", "bb", "c") + [replacement])
    assert child.data() == "inside" and child.parent().row() == 0
    assert not removed.isValid() and not model.find_node(str(tmp_path / "dir2" / "removed"))
    assert not model.find_node(replacement.path).is_dir
    assert last.data() == "c" and last.row() == 4
    assert changes == [("drop", 1, 1), ("add", 3, 3), ("add", 5, 5)]
    changes.clear()
    model.refresh_root(files("dir1", "a", "b", "c") + [replacement])
    assert changes == [("drop", 3, 3)] and last.row() == 3
    changes.clear()
    # 插入排序键相同的新项时，已有节点仍排在它前面。
    model.refresh_root(files("dir1", "a", "B", "b", "c") + [replacement])
    assert changes == [("add", 3, 3)]
    assert [n.name for n in model._root_entries] == ["dir1", "a", "b", "B", "c", "dir2"]


def test_index_reuses_ancestors_and_filter_handles_noncanonical_paths(qapp, tmp_path, monkeypatch):
    folder = tmp_path / "level1" / "level2"
    docs = [str(folder / f"note{i}") for i in range(50)]
    index = {"root": str(tmp_path), "items": [("note", path) for path in docs]}
    result = scanner.match_name_index(index, "note")
    assert result["dirs"] == [str(folder.parent), str(folder)] and result["matches"] == docs
    model = cards.FileTreeModel()
    entries = [cards._DirEntry(f"note{i}", path, False) for i, path in enumerate(docs)]
    entries[1].path = os.path.join(str(folder), ".", "note1")
    model.set_project(str(folder), entries)
    proxy = cards.FileTreeFilterProxy()
    proxy.setSourceModel(model)
    assert proxy.rowCount() == 50
    normalized = []
    path_key = proxy._path_key
    monkeypatch.setattr(proxy, "_path_key", lambda path: normalized.append(path) or path_key(path))
    proxy.set_search_text("note", docs[:2])
    assert [proxy.index(i, 0).data() for i in range(proxy.rowCount())] == ["note0", "note1"]
    assert sorted(normalized) == sorted([*docs[:2], entries[1].path])
    other = cards.FileTreeModel()
    other.set_project(str(folder), entries[2:])
    proxy.setSourceModel(other)
    assert proxy.rowCount() == 0
    proxy.set_loaded_matches("note4", {docs[4]}, set())
    assert proxy.index(0, 0).data() == "note4"


def test_tree_copy_and_cut_keep_filtered_and_unfiltered_selection(qtbot, tmp_path, monkeypatch):
    card = cards.FileTreeCard()
    qtbot.addWidget(card)
    card._project_root = str(tmp_path)
    entries = [cards._DirEntry(name, str(tmp_path / name), False) for name in ("aa", "ab", "bb", "bc")]
    card._source_model.set_project(str(tmp_path), entries)
    card._tree_view.selectAll()
    with monkeypatch.context() as patch:
        patch.setattr(card._tree_view, "selected_source_paths", lambda: pytest.fail("连续选区无需逐行取索引"))
        card.copy_to_clipboard()
        assert card._clipboard == [(e.path, False) for e in entries]
        card.cut_to_clipboard()
        assert card._clipboard == [(e.path, True) for e in entries]
    card._proxy_model.set_loaded_matches("b", {e.path for e in entries[1:]}, set())
    card._tree_view.selectAll()
    card.copy_to_clipboard()
    assert card._clipboard == [(e.path, False) for e in entries[1:]]
    card.cut_to_clipboard()
    assert card._clipboard == [(e.path, True) for e in entries[1:]]


def test_project_arrow_and_count_interrupt(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: True))
    tray = ProjectTray("工作台", lambda: ["工作台", "草稿"], None)
    qtbot.addWidget(tray)
    tray.show()
    arrow = tray._chevron
    menu = _ProjectMenu(tray)
    menu.show()
    arrow._turn.setCurrentTime(Animations.HOVER_MS // 3)
    level = arrow.level
    assert 0 < level < 1
    edit = menu.search
    edit.setText("工作")
    edit._count_anim.setCurrentTime(Animations.HOVER_MS // 3)
    opacity = edit._count_level
    assert 0.55 < opacity < 1
    edit.setText("工作组")
    assert edit._count_level == opacity and edit._count == "0"
    menu.hide()
    assert arrow.level == pytest.approx(level)
    assert edit._count_level == 1 and not edit._count_anim.state()
    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: False))
    menu.show()
    edit.clear()
    assert arrow.level == 1 and not arrow._turn.state()
    assert edit._count_level == 1 and not edit._count_anim.state()
    menu.hide()
    assert arrow.level == 0 and not arrow._turn.state()
