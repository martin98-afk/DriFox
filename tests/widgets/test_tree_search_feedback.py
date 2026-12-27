"""真实目录、异步扫描及菜单状态切换。"""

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
