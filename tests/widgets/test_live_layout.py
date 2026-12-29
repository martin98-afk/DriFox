"""新增控件不需要逐个登记，失败后原有输入与信号仍然有效。"""

import ast
import sys

import pytest
from PyQt5 import sip
from PyQt5.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QPushButton, QWidget

from drifox_zero.loaders.live_source import Change, ReloadTransaction
from plugins.qt_frontend import live_ui
from plugins.qt_frontend.widgets.live_component import binding_for, rebuild_widget


class Panel(QWidget):
    def __init__(self):
        super().__init__()
        self.calls = 0
        self.edit = QLineEdit(self)
        self.edit.insert("draft")
        QHBoxLayout(self).addWidget(self.edit)

    def on_click(self):
        self.calls += 1


def build(before, after):
    def method(code):
        body = "layout = QHBoxLayout(self)\n" + code + "\nlayout.addWidget(self.edit)"
        return ast.parse("def setup_ui(self):\n" + "\n".join("    " + v for v in body.splitlines())).body[0]

    return Change(sys.modules[__name__], Panel, "setup_ui", method(before), method(after))


ADDED = """self.run = QPushButton("Run", self)
self.run.clicked.connect(self.on_click)
layout.addWidget(self.run)
layout.addWidget(QLabel("caption", self))"""


def test_ordinary_qt_add_click_and_unpublish_across_windows(qtbot):
    windows = (Panel(), Panel())
    for panel in windows:
        qtbot.addWidget(panel)
        panel.show()
    with ReloadTransaction() as undo:
        live_ui.refresh([build("", ADDED)], undo)
        undo.commit()
    for panel in windows:
        panel.run.click()
        assert panel.calls == 1 and panel.layout().indexOf(panel.run) == 0
        assert panel.layout().itemAt(1).widget().text() == "caption"
        assert panel.layout().indexOf(panel.edit) == 2 and panel.run.isVisible()
    old = windows[0].run
    with ReloadTransaction() as undo:
        live_ui.refresh([build(ADDED, "")], undo)
        assert not hasattr(windows[0], "run")
    assert windows[0].run is old
    old.click()
    assert windows[0].calls == 2
    with ReloadTransaction() as undo:
        live_ui.refresh([build(ADDED, "")], undo)
        undo.commit()
    qtbot.waitUntil(lambda: sip.isdeleted(old))
    for panel in windows:
        assert panel.layout().count() == 1 and panel.layout().indexOf(panel.edit) == 0
        assert panel.edit.isUndoAvailable() and panel.edit.text() == "draft"


def test_consecutive_fields_insert_before_the_next_existing_widget(qtbot):
    panel = Panel()
    qtbot.addWidget(panel)
    added = """self.search = QLineEdit(self)
layout.addWidget(self.search)
self.run = QPushButton("Find", self)
layout.addWidget(self.run)
self.cancel = QPushButton("Cancel", self)
layout.addWidget(self.cancel)"""

    def order():
        layout = panel.layout()
        assert layout is not None
        widgets = []
        for i in range(layout.count()):
            item = layout.itemAt(i)
            assert item is not None
            widgets.append(item.widget())
        return widgets

    with ReloadTransaction() as undo:
        live_ui.refresh([build("", added)], undo)
        assert order() == [panel.search, panel.run, panel.cancel, panel.edit]
        undo.commit()
    with ReloadTransaction() as undo:
        live_ui.refresh([build(added, "")], undo)
        assert order() == [panel.edit]
    assert order() == [panel.search, panel.run, panel.cancel, panel.edit]


@pytest.mark.parametrize("kind", ["QLineEdit", "QPlainTextEdit", "QTextEdit"])
def test_editor_style_changes_keep_drafts_across_windows_and_refuse_loss(qtbot, kind):
    windows = (Panel(), Panel())
    for panel in windows:
        qtbot.addWidget(panel)
    initial = f"self.search = {kind}(self)\nself.search.setPlaceholderText('查找')\nlayout.addWidget(self.search)"
    if kind == "QLineEdit":
        initial += "\nself.search.returnPressed.connect(self.on_click)"
    changed = initial.replace("查找", "搜索") + "\nself.search.setFixedWidth(193)"
    with ReloadTransaction() as undo:
        live_ui.refresh([build("", initial)], undo)
        undo.commit()
    for window in windows:
        assert window.search.placeholderText() == "查找"
    field = windows[1].search
    if kind == "QLineEdit":
        field.insert("draft")
        field.setSelection(1, 2)
    else:
        field.insertPlainText("draft")
        field.selectAll()
    for commit in (False, True):
        with ReloadTransaction() as undo:
            live_ui.refresh([build(initial, changed)], undo)
            for window in windows:
                assert window.search.placeholderText() == "搜索" and window.search.width() == 193
            if commit:
                undo.commit()
        assert field.placeholderText() == ("搜索" if commit else "查找")
        assert windows[1].search is field
    with pytest.raises(ValueError, match="仍有草稿"), ReloadTransaction() as undo:
        live_ui.refresh([build(changed, "")], undo)
    for window in windows:
        layout = window.layout()
        assert layout is not None and layout.indexOf(window.search) == 0
    if kind == "QLineEdit":
        assert field.text() == "draft" and field.selectedText() == "ra" and field.isUndoAvailable()
        field.returnPressed.emit()
        assert windows[1].calls == 1
    else:
        assert field.textCursor().selectedText() == "draft" and field.document().isUndoAvailable()
    field.undo()
    with ReloadTransaction() as undo:
        live_ui.refresh([build(changed, "")], undo)
        undo.commit()
    qtbot.waitUntil(lambda: sip.isdeleted(field))
    for window in windows:
        layout = window.layout()
        assert layout is not None and layout.count() == 1 and window.edit.text() == "draft"


def test_rejects_replaying_effects_or_overwriting_a_host_field(qtbot):
    panel = Panel()
    qtbot.addWidget(panel)
    for code in (
        ADDED + "\nself.run.click()",
        ADDED + '\nself.edit = QLabel("oops", self)\nlayout.addWidget(self.edit)',
        ADDED + "\nself.run.setText(self.do_work())",
    ):
        with pytest.raises(ValueError), ReloadTransaction() as undo:
            live_ui.refresh([build("", code)], undo)
        assert panel.layout().count() == 1 and not hasattr(panel, "run") and panel.calls == 0
        assert panel.edit.text() == "draft" and not panel.findChildren(QPushButton)


def test_discover_state_protocol_and_refuse_multiple_owners(qtbot):
    class StateLabel(QLabel):
        def export_live_state(self):
            return self.text()

        def restore_live_state(self, value):
            self.setText(value)
            return True

    owner = QWidget()
    qtbot.addWidget(owner)
    owner.label = old = StateLabel("retained", owner)
    QHBoxLayout(owner).addWidget(old)
    owner.another = old
    assert binding_for(old) is None
    del owner.another
    with ReloadTransaction() as undo:
        assert rebuild_widget(old, undo) is owner.label and owner.label.text() == "retained"
    assert owner.label is old and owner.layout().itemAt(0).widget() is old


class StatefulButton(QPushButton):
    def export_live_state(self):
        return self.text()

    def restore_live_state(self, value):
        self.setText(value)
        return True


def test_new_control_survives_rebuild_then_can_be_removed(qtbot):
    panel = Panel()
    qtbot.addWidget(panel)
    panel.show()
    code = """self.run = StatefulButton(self)
self.run.setFixedWidth(55)
self.run.clicked.connect(self.on_click)
layout.addWidget(self.run)"""
    with ReloadTransaction() as undo:
        live_ui.refresh([build("", code)], undo)
        undo.commit()
    old = panel.run
    old.setText("active")
    for commit in (False, True):
        with ReloadTransaction() as undo:
            updated = rebuild_widget(old, undo)
            assert tuple(panel._live_insertions.values()) == (updated,)
            if commit:
                undo.commit()
        assert tuple(panel._live_insertions.values()) == (updated if commit else old,)
        panel.run.click()
        assert panel.run.text() == "active" and panel.run.width() == 55
    assert panel.calls == 2
    with ReloadTransaction() as undo:
        live_ui.refresh([build(code, "")], undo)
        undo.commit()
    assert not panel._live_insertions and not hasattr(panel, "run") and panel.layout().count() == 1


def test_existing_local_and_inline_captions_keep_identity_and_roll_back(qtbot):
    panel = Panel()
    qtbot.addWidget(panel)
    action = QPushButton("Run", panel)
    action.clicked.connect(panel.on_click)
    caption = QLabel("Caption", panel)
    layout = panel.layout()
    assert isinstance(layout, QHBoxLayout)
    layout.insertWidget(0, action)
    layout.insertWidget(1, caption)
    before = """action = QPushButton("Run", self)
action.clicked.connect(self.on_click)
layout.addWidget(action)
layout.addWidget(QLabel("Caption", self))"""
    after = before.replace("Run", "Go").replace("Caption", "Title")
    for commit in (False, True):
        with ReloadTransaction() as undo:
            live_ui.refresh([build(before, after)], undo)
            assert (action.text(), caption.text()) == ("Go", "Title")
            assert layout.indexOf(action) == 0
            if commit:
                undo.commit()
        assert (action.text(), caption.text()) == (("Go", "Title") if commit else ("Run", "Caption"))
    action.click()
    assert panel.calls == 1
    assert panel.edit.isUndoAvailable() and panel.edit.text() == "draft"


def test_anonymous_layout_caption_does_not_guess_at_runtime_labels(qtbot):
    panel = Panel()
    qtbot.addWidget(panel)
    layout = panel.layout()
    assert layout is not None
    for value in ("same", "same", "dynamic"):
        layout.addWidget(QLabel(value, panel))
    before = 'layout.addWidget(QLabel("same", self))\nlayout.addWidget(QLabel("old", self))'
    with ReloadTransaction() as undo:
        live_ui.refresh([build(before, before.replace("same", "one").replace("old", "new"))], undo)
        undo.commit()
    assert [w.text() for w in panel.findChildren(QLabel)] == ["same", "same", "dynamic"]


def test_retitle_live_controls_keeps_dynamic_connections_and_rolls_back(qtbot):
    panel = Panel()
    qtbot.addWidget(panel)
    with ReloadTransaction() as undo:
        live_ui.refresh([build("", ADDED)], undo)
        undo.commit()
    action = getattr(panel, "run")
    label = panel.findChild(QLabel)
    assert label is not None
    clicks = []
    action.clicked.connect(lambda: clicks.append(True))
    new = ADDED.replace("Run", "Execute").replace("caption", "title")
    for commit in (False, True):
        with ReloadTransaction() as undo:
            live_ui.refresh([build(ADDED, new)], undo)
            assert getattr(panel, "run") is action and panel.findChild(QLabel) is label
            assert action.text() == "Execute" and label.text() == "title"
            if commit:
                undo.commit()
        assert (action.text(), label.text()) == (("Execute", "title") if commit else ("Run", "caption"))
    action.click()
    assert clicks == [True] and panel.calls == 1
