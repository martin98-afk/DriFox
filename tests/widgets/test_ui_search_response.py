"""大目录定位、会话查找和默认控件的交互回归。"""

from importlib import import_module

from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.qt.controls import ComboBox, LineEdit, TransparentPushButton, refresh_field_styles
from plugins.qt_frontend.utils.design_tokens import Animations, Colors
from plugins.qt_frontend.widgets.message_search import MessageSearchBar, search_highlight_script
from tests.widgets.test_message_search import search_page  # noqa: F401


def test_directory_lookup_tracks_mutations_and_releases_old_paths(qapp, tmp_path):
    cards = import_module("plugins.file-tree.ui.cards")
    model = cards.FileTreeModel()
    folder = tmp_path / "资料"
    child = folder / "说明.txt"

    def entry(path, directory=False):
        return cards._DirEntry(path.name, str(path), directory)

    model.set_project(str(tmp_path), [entry(folder, True)])
    model.populate_children(str(folder), [entry(child)])
    original = model.find_node(str(child))
    assert model._index_for_node(original).parent().row() == 0
    model.refresh_root([entry(tmp_path / "abc", True), entry(folder, True)])
    assert model._index_for_node(original).parent().row() == 1
    renamed = tmp_path / "项目"
    model.rename_node(str(folder), renamed.name)
    assert model.find_node(str(child)) is None
    assert model.find_node(str(renamed / child.name)) is original
    assert original.path == str(renamed / child.name)
    model.refresh_children(str(renamed), [])
    assert model.find_node(original.path) is None
    assert not model._index_for_node(original).isValid()
    model.add_node(str(renamed), entry(renamed / child.name))
    assert model.find_node(original.path) is not None
    model.remove_node(str(renamed))
    assert model.find_node(original.path) is None
    model.set_project(str(renamed), [])
    assert model.find_node(str(tmp_path / "abc")) is None


def test_field_styles_shared_only_within_refresh(qtbot, monkeypatch):
    host = QWidget()
    qtbot.addWidget(host)
    fields = [ComboBox(host) for _ in range(10)]
    custom = LineEdit(host)
    custom.setStyleSheet("color: red;")
    calls = []
    original = ComboBox._style

    def counted(self, colors):
        calls.append(self)
        return original(self, colors)

    monkeypatch.setattr(ComboBox, "_style", counted)
    for i, color in enumerate(("#c0ffee", "#123456"), 1):
        monkeypatch.setattr(Colors, "SCROLLBAR_HANDLE_BG", color)
        refresh_field_styles(host)
        assert all(color in field.styleSheet() for field in fields)
        assert len(calls) == i
        assert custom.styleSheet() == "color: red;"


def test_refresh_skips_retired_and_reparented_fields(qtbot, monkeypatch):
    from PyQt5 import sip

    host, other = QWidget(), QWidget()
    qtbot.addWidget(host)
    qtbot.addWidget(other)
    moved, retired = LineEdit(host), LineEdit(host)
    old = moved.styleSheet()
    moved.setParent(other)
    sip.delete(retired)
    monkeypatch.setattr(Colors, "INPUT_FOCUS_BORDER", "#fe019a")
    refresh_field_styles(host)
    assert moved.styleSheet() == old
    refresh_field_styles(other)
    assert "#fe019a" in moved.styleSheet()


def test_search_focus_and_text_button_reverse(qapp, qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    bar = MessageSearchBar()
    qtbot.addWidget(bar)
    bar.resize(360, 42)
    bar.show_search("查找")
    qapp.processEvents()
    assert isinstance(bar.input, LineEdit)
    bar.close_button.setFocus()
    bar.input.setFocus()
    motion = bar.input._focus_motion
    assert motion and motion.state()
    motion.setCurrentTime(30)
    assert 0 < bar.input._focus_level < 1 and not bar.grab().isNull()
    bar.hide()
    assert not motion.state()
    button = TransparentPushButton("新建文件")
    qtbot.addWidget(button)
    button.setFocusPolicy(Qt.NoFocus)
    button.show()
    idle = button.grab().toImage()
    qapp.sendEvent(button, QEvent(QEvent.Enter))
    tint = button._tint_motion
    tint.setCurrentTime(30)
    mid = button.grab().toImage()
    assert mid != idle
    qapp.sendEvent(button, QEvent(QEvent.Leave))
    assert tint.startValue() == tint.progress and button.grab().toImage() == mid
    button.hide()
    assert not tint.state() and tint.progress == 0
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    button.show()
    qapp.sendEvent(button, QEvent(QEvent.Enter))
    assert not tint.state() and tint.progress == 1


def test_first_match_skips_unneeded_tail_and_can_jump_to_it(search_page):  # noqa: F811
    load, js = search_page
    load("<p>" + "词<b>条</b> " * 3000 + "终点</p>")
    js("""window.visited=0;
        const walk = document.createTreeWalker.bind(document);
        document.createTreeWalker = (...args) => {
            const w = walk(...args);
            return {nextNode(){ window.visited++; return w.nextNode(); }};
        }""")
    assert js(search_highlight_script("词条", 0)) is not None
    assert js("window.visited") < 2000
    assert js(search_highlight_script("词条", 2999)) is not None
    assert js("Array.from(document.querySelectorAll('[data-dfx-find-active]'), e=>e.textContent).join('')") == "词条"
    js(search_highlight_script("", -1))
    assert js("document.querySelector('p').textContent === '词条 '.repeat(3000)+'终点'")
