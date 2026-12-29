"""真实输入区长草稿。首拍可读可改，后续只改变排版，不改文档。"""

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QInputMethodEvent, QTextCursor

from tests.widgets.test_input_draft_per_session import _make_host


def _log(tag):
    return "".join(f"{tag} {i} 中文日志🥕 0123456789 abcdefghijklmnopqrstuvwxyz\n" for i in range(2600))


@pytest.fixture
def editor(qtbot, qapp):
    host = _make_host()
    edit = host.input_area
    qtbot.addWidget(edit)
    edit.resize(640, 50)
    edit.show()
    qapp.processEvents()
    return host


def test_history_tail_edit_and_reading_position(editor, qtbot):
    edit = editor.input_area
    text = _log("甲") + "汇总"
    doc = edit.document()
    drafts = []
    edit.draftTextChanged.connect(drafts.append)
    edit.load_history([text])
    qtbot.keyClick(edit, Qt.Key_Up)
    assert edit.textCursor().atEnd() and edit.cursorRect().intersects(edit.viewport().rect())
    assert doc.toPlainText() == text and not doc.isModified() and not doc.isUndoAvailable()
    assert not doc.begin().isVisible() and doc.lastBlock().isVisible()
    event = QInputMethodEvent()
    event.setCommitString("一下")
    edit.inputMethodEvent(event)
    assert doc.toPlainText() == text + "一下"
    bar = edit.verticalScrollBar()
    bar.setValue(bar.maximum() - 150)
    y = edit.cursorRect().top()
    revision = doc.revision()
    qtbot.waitUntil(lambda: doc.begin().isVisible(), timeout=5000)
    assert abs(edit.cursorRect().top() - y) <= 1
    assert doc.revision() == revision and drafts == [text, text + "一下"]
    edit.undo()
    assert edit.toPlainText() == text and not doc.isUndoAvailable()


def test_session_and_history_replacement_while_busy(editor, qtbot):
    edit = editor.input_area
    a, b = _log("甲"), _log("乙")
    editor._input_draft_texts = {"sid-a": a, "sid-b": b}
    for session, text in (("sid-a", a), ("sid-b", b)):
        editor._current_session_id = session
        editor._restore_input_draft_for_session(session)
        assert not edit.document().begin().isVisible()
        assert edit.textCursor().atEnd() and edit.toPlainText() == text
    edit.clear()
    edit.load_history([a, a + "修改", b])
    for text in (a, a + "修改", b):
        qtbot.keyClick(edit, Qt.Key_Up)
        assert edit.toPlainText() == text and edit.textCursor().atEnd()
    qtbot.keyClick(edit, Qt.Key_Escape)
    edit.insertPlainText("新消息")
    qtbot.wait(50)
    assert edit.document().begin().isVisible() and edit.toPlainText() == "新消息"
    assert edit.cursorRect().intersects(edit.viewport().rect())


def test_history_jump_select_all_and_undo(editor, qtbot):
    edit = editor.input_area
    text = _log("甲")
    edit.load_history([text])
    qtbot.keyClick(edit, Qt.Key_Up)
    doc = edit.document()
    assert not doc.begin().isVisible()
    edit.moveCursor(QTextCursor.Start)
    assert doc.begin().isVisible() and edit.textCursor().atStart()
    assert edit.cursorRect().intersects(edit.viewport().rect())
    assert not doc.findBlockByNumber(1200).isVisible()
    edit.insertPlainText("先看这里\n")
    assert edit.textCursor().blockNumber() == 1
    assert not doc.findBlockByNumber(1200).isVisible()
    qtbot.waitUntil(lambda: doc.findBlockByNumber(1200).isVisible(), timeout=5000)
    assert edit.verticalScrollBar().value() == 0
    edit.clear()
    qtbot.keyClick(edit, Qt.Key_Up)
    edit.selectAll()
    assert edit.textCursor().selectionStart() == 0
    edit.insertPlainText("替换")
    assert edit.toPlainText() == "替换" and doc.begin().isVisible()
    edit.undo()
    assert doc.toPlainText() == text and doc.begin().isVisible() and doc.lastBlock().isVisible()
