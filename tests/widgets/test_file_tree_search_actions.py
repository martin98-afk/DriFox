from importlib import import_module

import pytest
from PyQt5.QtCore import Qt

cards = import_module("plugins.file-tree.ui.cards")
scanner = import_module("plugins.file-tree.ui.scanner")


@pytest.fixture
def tree(qtbot, tmp_path):
    card = cards.FileTreeCard()
    qtbot.addWidget(card)
    root = str(tmp_path)
    card._context_provider = lambda: {"workspace_paths": [root], "project_root": root, "is_dark": False}
    card._apply_latest_theme()
    card._first_show_done = True
    card.resize(410, 450)
    card._apply_root_entries(root, scanner.scan_directory(root))
    card.show()
    qtbot.wait(80)
    yield card
    card._cleanup_worker()


def test_keyboard_preview(tree, tmp_path, qtbot, monkeypatch):
    folder = tmp_path / "notes"
    folder.mkdir()
    for name in ("alpha.txt", "beta.txt"):
        (folder / name).touch()
    tree._on_refresh()
    qtbot.waitUntil(lambda: tree._source_model.find_node(str(folder)) is not None)
    qtbot.mouseClick(tree._search_btn, Qt.LeftButton)
    edit = tree._search_edit
    edit.setText("txt")
    qtbot.waitUntil(lambda: edit.accessibleDescription() == "匹配 2 项" and bool(tree._live_expanded))
    qtbot.wait(250)
    opened = []
    monkeypatch.setattr(tree, "_open_preview_tab", lambda path: opened.append(path) or True)
    qtbot.keyClick(edit, Qt.Key_Down)
    qtbot.keyClick(edit, Qt.Key_Down)
    qtbot.keyClick(edit, Qt.Key_Up)
    qtbot.keyClick(edit, Qt.Key_Return)
    assert opened == [str(folder / "alpha.txt")]
    assert edit.text() == "txt"
    qtbot.keyClick(edit, Qt.Key_Escape)
    assert not edit.text() and tree._search_bar.isHidden()


def test_no_results(tree, tmp_path, qtbot):
    (tmp_path / "other.md").touch()
    tree._on_refresh()
    qtbot.waitUntil(lambda: tree._proxy_model.rowCount() == 1)
    tree._open_search()
    tree._search_edit.setText("missing")
    qtbot.waitUntil(lambda: tree._search_edit.accessibleDescription() == "匹配 0 项")
    qtbot.wait(150)
    (tmp_path / "missing.md").touch()
    tree._on_refresh()
    qtbot.waitUntil(lambda: tree._proxy_model.rowCount() == 1, timeout=2500)
    assert tree._proxy_model.index(0, 0).data() == "missing.md"


def test_empty_create(tree, tmp_path, qtbot, monkeypatch):
    monkeypatch.setattr(cards.QInputDialog, "getText", lambda *args: ("notes", True))
    qtbot.mouseClick(tree._new_folder, Qt.LeftButton)
    assert (tmp_path / "notes").is_dir()
    assert tree._stack.currentWidget() is tree._scroll_area
    assert tree._proxy_model.index(0, 0).data() == "notes"
