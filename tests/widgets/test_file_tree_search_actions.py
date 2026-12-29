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


def test_create_actions_follow_panel_theme_without_explicit_colors(tree, qtbot):
    from PyQt5.QtGui import QPalette

    ctx = tree._context_provider()
    tree._context_provider = lambda: ctx
    for dark in (True, False):
        ctx["is_dark"] = dark
        tree._apply_latest_theme()
        qtbot.wait(10)
        assert (tree._colors["card_bg"].lightness() < 128) == dark
        for button in (tree._new_file, tree._new_folder):
            assert button.palette().color(QPalette.ButtonText) == tree._colors["text"]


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
    assert tree._search_hint.isVisible() and "回车" in tree._search_hint.text()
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


def test_return_reveals_folder_and_never_launches_external_app(tree, tmp_path, qtbot, monkeypatch):
    folder = tmp_path / "drafts"
    folder.mkdir()
    (tmp_path / "bundle.zip").touch()
    tree._on_refresh()
    qtbot.waitUntil(lambda: tree._proxy_model.rowCount() == 2)
    opened = []
    monkeypatch.setattr(tree, "_open_file", opened.append)
    edit = tree._search_edit
    tree._open_search()
    edit.setText("bundle")
    qtbot.keyClick(edit, Qt.Key_Return)
    assert not opened and tree._tree_view.currentIndex().data() == "bundle.zip"
    assert "打开方式" in tree._search_hint.text()
    tree._open_search()
    edit.setText("drafts")
    qtbot.keyClick(edit, Qt.Key_Return)
    assert tree._search_bar.isHidden()
    index = tree._tree_view.currentIndex()
    assert index.data() == "drafts" and tree._tree_view.isExpanded(index)


def test_return_opens_inline_preview_and_retains_query(tree, tmp_path, qtbot, monkeypatch):
    path = tmp_path / "meeting.txt"
    path.touch()
    tree._on_refresh()
    qtbot.waitUntil(lambda: tree._proxy_model.rowCount() == 1)
    monkeypatch.setattr(tree, "_open_preview_tab", lambda _: False)
    tree._open_search()
    tree._search_edit.setText("meeting")
    qtbot.keyClick(tree._search_edit, Qt.Key_Return)
    assert tree._preview_page.current_path() == str(path)
    assert tree._preview_page.isVisible()
    tree._close_preview()
    assert tree._search_bar.isVisible() and tree._search_edit.text() == "meeting"


def test_no_results(tree, tmp_path, qtbot):
    (tmp_path / "other.md").touch()
    tree._on_refresh()
    qtbot.waitUntil(lambda: tree._proxy_model.rowCount() == 1)
    tree._open_search()
    tree._search_edit.setText("missing")
    qtbot.waitUntil(lambda: tree._search_edit.accessibleDescription() == "匹配 0 项")
    assert "未找到" in tree._search_hint.text()
    (tmp_path / "missing.md").touch()
    tree._on_refresh()
    qtbot.waitUntil(lambda: tree._proxy_model.rowCount() == 1, timeout=2500)
    assert tree._proxy_model.index(0, 0).data() == "missing.md"


def _fill_create_dialog(tree, qtbot, *names):
    from PyQt5.QtCore import QTimer
    from PyQt5.QtWidgets import QDialog

    errors = []

    def submit():
        dialog = next(d for d in tree.findChildren(QDialog) if d.isVisible() and hasattr(d, "_edit"))
        try:
            for name in names:
                dialog._edit.setText(name)
                assert dialog._error.isHidden()
                qtbot.keyClick(dialog._edit, Qt.Key_Return)
                if dialog._accepted:
                    return
                assert dialog._edit.text() == name
                assert dialog.focusWidget() is dialog._edit
                assert dialog._error.isVisible()
                errors.append(dialog._edit.accessibleDescription())
        finally:
            if not dialog._accepted:
                dialog.reject()

    QTimer.singleShot(60, submit)
    return errors


@pytest.mark.parametrize("directory", [False, True])
def test_toolbar_create_in_populated_root(tree, tmp_path, qtbot, directory):
    from PyQt5.QtWidgets import QApplication

    (tmp_path / "existing.md").touch()
    tree._on_refresh()
    qtbot.waitUntil(lambda: tree._proxy_model.rowCount() == 1)
    name = "drafts" if directory else "draft.md"
    _fill_create_dialog(tree, qtbot, name)
    qtbot.mouseClick(tree._create_btn, Qt.LeftButton)
    menu = QApplication.activePopupWidget()
    assert menu is not None
    action = menu.actions()[int(directory)]
    qtbot.mouseClick(menu, Qt.LeftButton, pos=menu.actionGeometry(action).center())
    created = tmp_path / name
    assert created.is_dir() if directory else created.is_file()
    assert tree._tree_view.currentIndex().data() == name


def test_empty_create(tree, tmp_path, qtbot):
    _fill_create_dialog(tree, qtbot, "notes")
    qtbot.mouseClick(tree._new_folder, Qt.LeftButton)
    assert (tmp_path / "notes").is_dir()
    assert tree._stack.currentWidget() is tree._scroll_area
    assert tree._proxy_model.index(0, 0).data() == "notes"


def test_styled_input_dialog_uses_theme_mask_and_returns_text(tree):
    """新建文件/文件夹的输入弹窗走 MaskDialogBase 主题样式，而非原生 QInputDialog"""
    from PyQt5.QtCore import QTimer
    from PyQt5.QtWidgets import QDialog

    seen = {}

    def find_dialog():
        for dlg in tree.findChildren(QDialog):
            if dlg.isVisible() and hasattr(dlg, "_edit"):
                return dlg
        return None

    def confirm():
        dialog = find_dialog()
        seen["themed"] = dialog is not None and dialog.widget.objectName() == "fileTreeStyledDialog"
        dialog._edit.setText("  demo.md  ")
        dialog._accept()

    QTimer.singleShot(50, confirm)
    text, ok = cards._styled_input_dialog(
        tree._colors, "新建文件", hint="请输入文件名", parent_widget=tree
    )
    assert seen["themed"]
    assert ok and text.strip() == "demo.md"

    def cancel():
        find_dialog().reject()

    QTimer.singleShot(50, cancel)
    text, ok = cards._styled_input_dialog(tree._colors, "新建文件", parent_widget=tree)
    assert not ok and text == ""


def test_create_selects_entry_and_explains_hidden_file(tree, tmp_path, qtbot, monkeypatch):
    notices = []
    monkeypatch.setattr(tree, "_notify", lambda message, **kwargs: notices.append(message))
    _fill_create_dialog(tree, qtbot, "report.md")
    qtbot.mouseClick(tree._new_file, Qt.LeftButton)
    assert (tmp_path / "report.md").is_file()
    assert tree._tree_view.currentIndex().data() == "report.md"
    _fill_create_dialog(tree, qtbot, ".config")
    tree._create_new_file(str(tmp_path))
    assert (tmp_path / ".config").is_file()
    assert ".config" in notices[0] and "隐藏" in notices[0]

    def deny(*args, **kwargs):
        raise PermissionError

    with monkeypatch.context() as patch:
        patch.setattr(cards.Path, "mkdir", deny)
        errors = _fill_create_dialog(tree, qtbot, "readonly")
        tree._create_new_dir(str(tmp_path))
    assert "权限" in errors[0]
    assert not (tmp_path / "readonly").exists()


@pytest.mark.parametrize("directory", [False, True])
def test_create_corrects_name_without_reopening_dialog(tree, tmp_path, qtbot, directory):
    original = tmp_path / "report.md"
    original.write_bytes(b"keep")
    errors = _fill_create_dialog(tree, qtbot, " ", "dir/report.md", "report.md", "  report-2.md  ")
    tree._create_entry(str(tmp_path), directory=directory)
    assert len(errors) == 3
    assert "请输入" in errors[0] and "路径" in errors[1] and "已存在" in errors[2]
    assert original.read_bytes() == b"keep"
    created = tmp_path / "report-2.md"
    assert created.is_dir() if directory else created.is_file()
    assert tree._tree_view.currentIndex().data() == created.name


@pytest.mark.parametrize("found", [0, 100, 11000])
def test_index_delivery_retains_visible_matches_and_selection(tree, tmp_path, qtbot, monkeypatch, found):
    """相同结果无需再过滤；部分索引也不能把刚选好的文件挤掉。"""
    names = [f"doc-{i:05}.txt" for i in range(found)] + ["other.txt"]
    entries = [cards._DirEntry(name, str(tmp_path / name), False) for name in names]
    tree._apply_root_entries(str(tmp_path), entries)
    tree._open_search()
    tree._search_edit.setText("doc")
    tree._search_timer.stop()
    proxy = tree._proxy_model
    assert proxy.rowCount() == found
    if found:
        (tmp_path / names[found - 1]).touch()
        tree._tree_view.setCurrentIndex(proxy.index(found - 1, 0))
    index = {"root": str(tmp_path), "items": [(entry.name, entry.path) for entry in entries]}
    with monkeypatch.context() as patch:
        calls = []
        accept = proxy.filterAcceptsRow
        patch.setattr(proxy, "filterAcceptsRow", lambda *args: calls.append(args[0]) or accept(*args))
        tree._accept_name_index(index)
        assert proxy.rowCount() == found
        assert not calls
    if found:
        assert tree._tree_view.currentIndex().data() == names[found - 1]
        opened = []
        monkeypatch.setattr(tree, "_open_preview_tab", lambda path: opened.append(path) or True)
        qtbot.keyClick(tree._search_edit, Qt.Key_Return)
        assert opened == [entries[found - 1].path]
    assert tree._search_edit.accessibleDescription() == f"匹配{'至少' if found > 2000 else ''} {found} 项"
    tree._close_search()
    assert proxy.rowCount() == len(entries)


def test_partial_disk_results_extend_loaded_branches(tree, tmp_path):
    """索引截断时保留已加载的父链，并允许新增命中进入。"""
    folders = [tmp_path / name for name in ("alpha", "beta")]
    tree._apply_root_entries(str(tmp_path), [cards._DirEntry(p.name, str(p), True) for p in folders])
    path = str(folders[0] / "doc.txt")
    nested = str(folders[1] / "doc2.txt")
    tree._source_model.populate_children(str(folders[0]), [cards._DirEntry("doc.txt", path, False)])
    tree._open_search()
    tree._search_edit.setText("doc")
    tree._search_timer.stop()
    tree._source_model.populate_children(str(folders[1]), [cards._DirEntry("doc2.txt", nested, False)])
    tree._apply_tree_search({"matches": [nested], "dirs": [str(folders[1])], "truncated": True})
    proxy = tree._proxy_model
    assert proxy.rowCount() == 2
    assert [proxy.index(0, 0, proxy.index(i, 0)).data() for i in range(2)] == ["doc.txt", "doc2.txt"]
    tree._apply_tree_search({"matches": [nested], "dirs": [str(folders[1])]})
    assert proxy.rowCount() == 1 and proxy.index(0, 0).data() == "beta"


def test_index_delivery_keeps_manual_collapse(tree, tmp_path):
    """用户在索引完成前主动收起命中目录，相同结果不应再次把它展开。"""
    folder = tmp_path / "notes"
    folder.mkdir()
    path = folder / "doc.txt"
    path.touch()
    root = str(tmp_path)
    tree._apply_root_entries(root, scanner.scan_directory(root))
    tree._source_model.populate_children(str(folder), scanner.scan_directory(str(folder)))
    tree._tree_view.setAnimated(False)
    tree._open_search()
    tree._search_edit.setText("doc")
    tree._search_timer.stop()
    index = tree._proxy_model.index(0, 0)
    assert tree._tree_view.isExpanded(index)
    tree._tree_view.collapse(index)
    tree._accept_name_index(scanner.build_name_index(root))
    assert not tree._tree_view.isExpanded(index)
    assert tree._search_edit.accessibleDescription() == "匹配 1 项"
