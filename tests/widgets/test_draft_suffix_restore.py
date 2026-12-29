"""草稿开头改写时保留同一批日志的排版，独立计量首次与换稿。"""

import os
from time import perf_counter, thread_time

import pytest
from PyQt5.QtGui import QInputMethodEvent, QTextCursor

from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit

_LOG = "日志 🥕 0123456789 abcdefghijklmnopqrstuvwxyz\n" * 800


def _editor(qtbot, qapp):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    edit.resize(640, 50)
    edit.show()
    qapp.processEvents()
    return edit


def _restore(edit, text):
    edit.setPlainText(text)
    assert edit.textCursor().atStart()
    edit.moveCursor(QTextCursor.MoveOperation.End)
    assert edit.textCursor().atEnd() and edit.cursorRect().intersects(edit.viewport().rect())
    return edit.viewport().grab().toImage()


@pytest.mark.parametrize("undo", [True, False])
def test_shared_suffix_keeps_document_cursor_and_undo(qtbot, qapp, undo):
    edit = _editor(qtbot, qapp)
    doc = edit.document()
    assert doc is not None
    doc.setUndoRedoEnabled(undo)
    first, second = "旧问题\n" + _LOG + "尾", "新问题 🦊\n再加一行\n" + _LOG + "尾"
    frame = _restore(edit, first)
    edit.selectAll()
    changes, drafts = [], []
    doc.contentsChange.connect(lambda pos, removed, added: changes.append((pos, removed, added)))
    edit.draftTextChanged.connect(drafts.append)
    for target in (second, first):
        changes.clear()
        assert _restore(edit, target) == frame
        assert edit.document() is doc and edit.toPlainText() == doc.toPlainText() == target
        assert doc.blockCount() == target.count("\n") + 1
        assert not doc.isModified() and doc.isUndoRedoEnabled() == undo
        assert not doc.isUndoAvailable() and not doc.isRedoAvailable()
        assert len(changes) == 1 and changes[0][0] == 0 and max(changes[0]) < 8192
    assert drafts == [second, first]
    edit.inputMethodEvent(QInputMethodEvent("zhong", []))
    assert edit._ime_composing and edit.toPlainText() == first
    commit = QInputMethodEvent()
    commit.setCommitString("中")
    edit.inputMethodEvent(commit)
    assert not edit._ime_composing and doc.toPlainText() == first + "中"
    if undo:
        edit.undo()
        assert doc.toPlainText() == first and not doc.isUndoAvailable()


def test_shared_suffix_does_not_keep_stale_objects_or_soft_breaks(qtbot):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    doc = edit.document()
    assert doc is not None
    target = "新问题\n" + _LOG + "[[文件.md]]"
    previous = target.replace("新问题", "旧问题")
    edit.setPlainText(previous)
    edit.convert_placeholders_to_mentions(["文件.md"])
    assert "\ufffc" in doc.toRawText()
    edit.setPlainText(target)
    assert doc.toPlainText() == target and "\ufffc" not in doc.toRawText()
    edit.setPlainText(previous.replace("\n[[", "\u2028[["))
    assert "\u2028" in doc.toRawText()
    edit.setPlainText(target)
    assert doc.toPlainText() == target and "\u2028" not in doc.toRawText()
    assert doc.blockCount() == target.count("\n") + 1
    edit.setPlainText("带空格\xa0\r\n" + _LOG + "[[文件.md]]")
    assert doc.toPlainText() == "带空格 \n" + _LOG + "[[文件.md]]"


@pytest.mark.perf
def test_draft_restore_first_unrelated_and_changed_question(qtbot, qapp):
    """默认只用刚过阈值的小草稿，DRIFOX_DRAFT_ROWS=5000 可复测长文。"""
    edit = _editor(qtbot, qapp)
    count = int(os.environ.get("DRIFOX_DRAFT_ROWS", "400"))
    body = ("中文日志🥕 0123456789 abcdefghijklmnopqrstuvwxyz" * 2 + "\n") * count
    different = body.replace("中文日志🥕", "另一内容🍎")
    for case, text in (
        ("首次", "问题一\n" + body + "完"),
        ("不同正文", "问题二\n" + different + "完"),
        ("仅改首行", "问题三\n" + different + "完"),
    ):
        wall, cpu = perf_counter(), thread_time()
        frame = _restore(edit, text)
        elapsed, used = (perf_counter() - wall) * 1000, (thread_time() - cpu) * 1000
        assert not frame.isNull() and edit.toPlainText() == text
        print(f"{count} 行草稿{case}至文末首帧 {elapsed:.2f} ms，主线程 CPU {used:.2f} ms")


@pytest.mark.parametrize("undo", [True, False])
def test_middle_change_keeps_both_sides_and_caret(qtbot, qapp, undo):
    edit = _editor(qtbot, qapp)
    doc = edit.document()
    assert doc is not None
    doc.setUndoRedoEnabled(undo)
    first = _LOG + "旧问题\n" + _LOG + "尾"
    second = _LOG + "改成 🦊\n再加一行\n" + _LOG + "尾"
    frame = _restore(edit, first)
    changes, drafts = [], []
    doc.contentsChange.connect(lambda pos, removed, added: changes.append((pos, removed, added)))
    edit.draftTextChanged.connect(drafts.append)
    for target in (second, first):
        changes.clear()
        assert _restore(edit, target) == frame
        assert edit.document() is doc and edit.toPlainText() == doc.toPlainText() == target
        assert doc.blockCount() == target.count("\n") + 1
        assert not doc.isModified() and doc.isUndoRedoEnabled() == undo
        assert not doc.isUndoAvailable() and not doc.isRedoAvailable()
        assert len(changes) == 1
        pos, removed, added = changes[0]
        assert pos > 20000 and max(removed, added) < 12000
    assert drafts == [second, first]
