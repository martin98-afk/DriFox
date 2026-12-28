"""编辑器大段删除、批量附件恢复和键盘翻页。"""

import re
from itertools import product

from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QTextCursor
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit, placeholder_names, strip_placeholders
from plugins.qt_frontend.widgets.conversation.attachment_input_mixin import AttachmentInputMixin
from plugins.qt_frontend.widgets.flow_layout import FlowLayout


def test_placeholder_boundaries():
    old = re.compile(r"\[\[([^\]]*)\]\]")
    for parts in product(("[", "]", "字", "\n"), repeat=7):
        raw = "".join(parts)
        assert placeholder_names(raw) == old.findall(raw)
        assert strip_placeholders(raw) == old.sub("", raw)
    raw = "[[x" * 100000 + "] [[有效]]"
    assert placeholder_names(raw) == ["有效"]
    assert strip_placeholders(raw) == raw[:-6]


def test_unicode_history_restore_and_remove(qtbot, monkeypatch):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    monkeypatch.setattr(edit, "_collect_assistant_name_colors", lambda: {"同事": "#558899"})
    raw = "前🦊 [[资料🚀.txt]] 🪐 @同事\n[[b]] 后"
    edit.setPlainText(raw)
    drafts = []
    edit.draftTextChanged.connect(drafts.append)
    edit.convert_placeholders_to_mentions(["资料🚀.txt", "b"])
    assert drafts == [raw]
    assert edit.document().toRawText().count("\ufffc") == 3
    assert edit._file_mention_at(4) == "资料🚀.txt"
    assert edit.remove_mention_objects("b")
    assert edit.toPlainText() == raw.replace("[[b]] ", "")
    cursor = edit.textCursor()
    cursor.setPosition(5)
    edit.setTextCursor(cursor)
    monkeypatch.setattr(edit, "_mention_root_dir", lambda: None)
    qtbot.keyClick(edit, Qt.Key_Backspace)
    cursor = edit.textCursor()
    cursor.movePosition(QTextCursor.Start, QTextCursor.KeepAnchor)
    assert cursor.selectedText() == "前🦊 @资料🚀.txt"


def test_delete_without_scanning_prior_blocks(qtbot, monkeypatch):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    edit.setPlainText("行\n" * 5000 + "甲乙丙")
    edit.moveCursor(QTextCursor.End)
    doc = edit.document()

    def fail():
        raise AssertionError("普通删除不应从第一段查找胶囊")

    monkeypatch.setattr(doc, "begin", fail)
    qtbot.keyClick(edit, Qt.Key_Backspace)
    edit.moveCursor(QTextCursor.Left)
    qtbot.keyClick(edit, Qt.Key_Delete)
    assert edit.toPlainText().endswith("\n甲")


def test_attachment_pager_keeps_focus_and_reverses(qtbot, qapp, monkeypatch):
    class Tray(AttachmentInputMixin):
        _MAX_VISIBLE_CHIPS = 2

        def _preview_input_image(self, path):
            pass

    tray = Tray()
    host = tray._attach_container = QWidget()
    qtbot.addWidget(host)
    host.resize(450, 90)
    tray._attach_layout = FlowLayout(host)
    tray._attachments = ["a.png", "b.png", "c.png", "d.png", "e.png"]
    tray._rebuild_attachment_chips()
    qapp.processEvents()
    paths, more = tray._rendered_chips()
    assert paths == ["a.png", "b.png"]
    first = tray._attach_layout.itemAt(0).widget()
    tray._attachments.remove("b.png")
    tray._rebuild_attachment_chips()
    assert tray._attach_layout.itemAt(0).widget() is first
    assert tray._rendered_chips() == (["a.png", "c.png"], more)
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    more._hover.set_hovered(False, animate=False)
    before = more.grab().toImage()
    qapp.sendEvent(more, QEvent(QEvent.Enter))
    more._hover.setCurrentTime(40)
    level = more._hover.progress
    assert 0 < level < 1 and more.grab().toImage() != before
    qapp.sendEvent(more, QEvent(QEvent.Leave))
    assert more._hover.startValue() == level
    more.setFocus()
    for key, expected in ((Qt.Key_Space, ["d.png", "e.png"]), (Qt.Key_Return, ["a.png", "c.png"])):
        qtbot.keyClick(more, key)
        qapp.processEvents()
        assert tray._rendered_chips() == (expected, more)
        assert more.hasFocus()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    more._hover.set_hovered(True)
    assert not more._hover.state() and more._hover.progress == 1
    more.hide()
    assert more._hover.progress == 0
