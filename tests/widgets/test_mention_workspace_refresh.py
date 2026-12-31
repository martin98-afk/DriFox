"""工作区文件批量变化时，@ 目录索引与可见条目必须同时更新。"""

import weakref
from threading import Event, current_thread, main_thread

import pytest

from plugins.qt_frontend.widgets.cards.floating import file_mention_card as mention


@pytest.fixture
def card(qtbot, monkeypatch):
    widget = mention.FileMentionCard()
    qtbot.addWidget(widget)
    monkeypatch.setattr(widget, "_fetch_session_items", lambda project: [])
    monkeypatch.setattr(widget, "_collect_mention_items", lambda: [])
    return widget


def _flush_change(card, path):
    card._on_directory_changed(str(path))
    card._incr_timer.stop()
    card._do_incremental_update()


def test_folder_replaced_by_same_named_file_keeps_no_children(qtbot, tmp_path, card):
    old = tmp_path / "source"
    old.mkdir()
    module = old / "module.py"
    module.touch()
    card.show_card(str(tmp_path), "source")
    qtbot.waitUntil(lambda: not card._cache_dirty)
    assert len(card._file_cache) == 2

    module.unlink()
    old.rmdir()
    old.touch()
    _flush_change(card, tmp_path)
    qtbot.waitUntil(lambda: not card._cache_dirty)
    assert [(row["type"], row["name"]) for row in card._file_cache] == [("file", "source")]
    assert not card.enter_selected_dir()
    with qtbot.waitSignal(card.fileSelected) as signal:
        card.select_current()
    assert signal.args == [str(old)]


def test_visible_update_reads_new_subtree_off_thread_and_obeys_limit(qtbot, tmp_path, card, monkeypatch):
    root = str(tmp_path)
    card.show_card(root)
    qtbot.waitUntil(lambda: not card._cache_dirty)
    sub = tmp_path / "nested"
    sub.mkdir()
    for i in range(50):
        (sub / f"{i}.py").touch()
    scans = []
    scandir = mention.os.scandir

    def track(path):
        if path in (root, str(sub)):
            scans.append(current_thread())
        return scandir(path)

    monkeypatch.setattr(mention, "MAX_SCAN_ITEMS", 12)
    monkeypatch.setattr(mention.os, "scandir", track)
    _flush_change(card, tmp_path)
    qtbot.waitUntil(lambda: not card._cache_dirty)
    assert scans and main_thread() not in scans
    assert len(card._file_cache) == 12
    assert card._watched_dirs == {root}
    assert card.enter_selected_dir()
    assert sum(row["type"] == "file" for row in card._filtered_items) == 11


def test_hidden_update_defers_scan_until_open(qtbot, tmp_path, card, monkeypatch):
    root = str(tmp_path)
    card.show_card(root)
    qtbot.waitUntil(lambda: not card._cache_dirty)
    card.dismiss()
    (tmp_path / "added.py").touch()
    with monkeypatch.context() as patch:
        patch.setattr(mention.os, "scandir", lambda _: pytest.fail("隐藏卡片不应读取文件清单"))
        _flush_change(card, tmp_path)
    assert card._cache_dirty and not card._scanning
    card.show_card(root, "added")
    qtbot.waitUntil(lambda: not card._cache_dirty)
    assert card._filtered_items[card._selected_index]["name"] == "added.py"


def test_changes_during_scan_are_rechecked(qtbot, tmp_path, card, monkeypatch):
    root = str(tmp_path)
    (tmp_path / "first").touch()
    card.show_card(root)
    qtbot.waitUntil(lambda: not card._cache_dirty)
    started, release = Event(), Event()
    scan = mention._scan_tree

    def blocked(*args):
        data = scan(*args)
        started.set()
        release.wait(5)
        return data

    monkeypatch.setattr(mention, "_scan_tree", blocked)
    card.invalidate_cache()
    card.show_card(root, "second")
    try:
        qtbot.waitUntil(started.is_set)
        (tmp_path / "second").touch()
        card._on_directory_changed(root)
        assert card._incr_timer.isActive()
    finally:
        release.set()
        qtbot.waitUntil(lambda: not card._scanning)
    qtbot.waitUntil(lambda: card._filtered_items[card._selected_index]["name"] == "second")


def test_missing_workspace_keeps_other_labels_and_is_not_selectable(qtbot, tmp_path, card):
    roots = [tmp_path / parent / "source" for parent in ("one", "offline", "three")]
    for root in (roots[0], roots[2]):
        root.mkdir(parents=True)
        (root / "file.py").touch()
    card.show_card(str(roots[0]), additional_roots=[str(path) for path in roots[1:]])
    qtbot.waitUntil(lambda: not card._cache_dirty)
    assert [row["name"] for row in card._file_cache if row["type"] == "dir"] == ["source", "source (3)"]
    assert card.resolve_mention_path("source (3)/file.py") == str(roots[2] / "file.py")


def test_browsing_only_a_folder_skips_history_and_providers(qtbot, tmp_path, card, monkeypatch):
    folder = tmp_path / "folder"
    folder.mkdir()
    (folder / "test.py").touch()
    reads = []
    monkeypatch.setattr(card, "_fetch_session_items", lambda project: reads.append("history") or [])
    monkeypatch.setattr(card, "_collect_mention_items", lambda: reads.append("providers") or [])
    card.show_card(str(tmp_path), "folder/")
    qtbot.waitUntil(lambda: not card._cache_dirty)
    assert reads == []
    assert card._filtered_items[-1]["name"] == "test.py"
    assert card.go_up()
    qtbot.waitUntil(lambda: "history" in reads)
    assert "providers" in reads


def test_scan_releases_recursive_state_without_waiting_for_gc(tmp_path):
    class Rules(mention.IgnoreRules):
        pass

    (tmp_path / "nested").mkdir()
    rules = Rules([])
    reference = weakref.ref(rules)
    items, _, _, _ = mention._scan_tree(str(tmp_path), rules, 10)
    del rules
    assert items and reference() is None


def test_missing_root_cannot_confirm_previous_selection_and_rebinds(qtbot, tmp_path, card):
    root = tmp_path / "workspace"
    root.mkdir()
    target = root / "module.py"
    target.touch()
    card.show_card(str(root), "module")
    qtbot.waitUntil(lambda: not card._cache_dirty)
    target.unlink()
    root.rmdir()
    _flush_change(card, root)
    qtbot.waitUntil(lambda: not card._scanning)
    with qtbot.assertNotEmitted(card.fileSelected):
        card.select_current()
    assert card._filtered_items[0]["type"] == "empty_hint"
    root.mkdir()
    target.touch()
    card.show_card(str(root), "module")
    qtbot.waitUntil(lambda: not card._cache_dirty)
    assert str(root) in card._fs_watcher.directories()
    assert card._filtered_items[card._selected_index]["path"] == str(target)
