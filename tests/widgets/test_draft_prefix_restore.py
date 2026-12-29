"""不同会话、输入历史之间恢复相近的长文稿。"""

import pytest
from PyQt5.QtGui import QInputMethodEvent, QTextCharFormat, QTextCursor

from tests.widgets.test_input_draft_per_session import _make_host


@pytest.mark.parametrize("undo", [True, False])
def test_restore_shared_draft_prefix_keeps_layout_and_session_state(qtbot, qapp, undo):
    host = _make_host()
    edit = host.input_area
    qtbot.addWidget(edit)
    edit.resize(630, 50)
    edit.show()
    qapp.processEvents()
    doc = edit.document()
    doc.setUndoRedoEnabled(undo)
    start = "日志 🥕 中文 0123456789 abcdefghijklmnopqrstuvwxyz\n" * 1000
    a = start + "旧问题"
    b = start + "新问题 🦊\n再来一行"
    host._input_draft_texts = {"sid-a": a, "sid-b": b}

    def switch(sid):
        host._current_session_id = sid
        host._restore_input_draft_for_session(sid)
        assert edit.textCursor().atEnd() and edit.document() is doc
        assert edit.cursorRect().intersects(edit.viewport().rect())
        assert not doc.isModified() and doc.isUndoRedoEnabled() == undo
        assert not doc.isUndoAvailable() and not doc.isRedoAvailable()
        assert edit.toPlainText() == doc.toPlainText() == host._input_draft_texts[sid]

    switch("sid-a")
    edit.selectAll()
    changes, drafts = [], []
    doc.contentsChange.connect(lambda pos, removed, added: changes.append(pos))
    edit.draftTextChanged.connect(drafts.append)
    switch("sid-b")
    switch("sid-a")
    assert changes and min(changes) >= 32768
    assert drafts == [b, a]
    assert host._input_draft_texts == {"sid-a": a, "sid-b": b}

    edit.inputMethodEvent(QInputMethodEvent("zhong", []))
    assert edit._ime_composing and edit.toPlainText() == a
    commit = QInputMethodEvent()
    commit.setCommitString("中")
    edit.inputMethodEvent(commit)
    assert not edit._ime_composing and host._input_draft_texts == {"sid-a": a + "中", "sid-b": b}
    if undo:
        edit.undo()
        assert edit.toPlainText() == a and not doc.isUndoAvailable()
    switch("sid-b")
    switch("sid-a")
    assert edit.toPlainText() == (a if undo else a + "中")


def test_restore_falls_back_after_edits_and_clears_formats(qtbot):
    edit = _make_host().input_area
    qtbot.addWidget(edit)
    text = "🍎 中文 English\n" * 3000
    edit.setPlainText(text + "甲")
    first = QTextCursor(edit.document())
    first.movePosition(QTextCursor.NextCharacter, QTextCursor.KeepAnchor)
    fmt = QTextCharFormat()
    fmt.setFontItalic(True)
    first.setCharFormat(fmt)
    edit.setPlainText(text + "乙")
    assert edit.textCursor().atStart()
    assert not edit.textCursor().charFormat().fontItalic()
    assert not edit.document().isUndoAvailable()
    edit.setPlainText(text[:18000] + "丙" + text[18000:] + "丁")
    assert edit.textCursor().atStart()
    assert edit.toPlainText() == text[:18000] + "丙" + text[18000:] + "丁"
    edit.setPlainText(text.replace("\n", "\r\n") + "戊")
    assert edit.toPlainText() == text + "戊"


def test_restore_never_reuses_normalized_soft_break_as_paragraph(qtbot):
    edit = _make_host().input_area
    qtbot.addWidget(edit)
    text = "🍎 中文 English\n" * 3000
    edit.setPlainText(text.replace("\n", "\u2028", 1) + "甲")
    assert edit.toPlainText() == text + "甲"
    edit.setPlainText(text + "乙")
    assert edit.document().blockCount() == 3001
    assert edit.toPlainText() == text + "乙"
