"""输入框连续调宽时保留阅读位置、选区和未保存的编辑。"""

import pytest
from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtGui import QTextCursor

from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit


@pytest.fixture
def editor(qtbot, qapp):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    edit.resize(680, 60)
    edit.show()
    qapp.processEvents()
    return edit


def _settle(edit, qtbot):
    doc = edit.document()
    qtbot.waitUntil(lambda: not edit._draft_layout.isActive(), timeout=5000)
    assert all(doc.findBlockByNumber(i).isVisible() for i in range(doc.blockCount()))


def _open(edit, qtbot):
    text = "".join(f"{r:05} 开始 中文日志🥕 0123456789 abcdefghijklmnopqrstuvwxyz 结果\n" for r in range(1800)) + "末行"
    edit.load_history([text])
    qtbot.keyClick(edit, Qt.Key.Key_Up)
    _settle(edit, qtbot)
    return text


@pytest.mark.parametrize("history", [True, False], ids=["history", "replace"])
def test_few_long_paragraphs_restore_and_resize(editor, qtbot, history):
    text = ("记录🦊 0123456789 abcdefghijklmnopqrstuvwxyz " * 120 + "\n") * 40 + "末行"
    doc = editor.document()
    if history:
        editor.load_history([text])
        qtbot.keyClick(editor, Qt.Key.Key_Up)
        assert not doc.begin().isVisible()
    else:
        editor.setPlainText(text)
        assert editor.textCursor().atStart() and doc.begin().isVisible()
        editor.moveCursor(QTextCursor.MoveOperation.End)
    assert not doc.findBlockByNumber(20).isVisible() and doc.toPlainText() == text
    assert editor.textCursor().atEnd() and editor.cursorRect().intersects(editor.viewport().rect())
    _settle(editor, qtbot)
    assert editor.cursorRect().intersects(editor.viewport().rect())
    revision = doc.revision()
    drafts = []
    editor.draftTextChanged.connect(drafts.append)
    for width in (510, 750, 420, 680):
        editor.resize(width, editor.height())
        assert not doc.begin().isVisible() and doc.lastBlock().isVisible()
        assert editor.cursorRect().intersects(editor.viewport().rect())
    _settle(editor, qtbot)
    assert doc.revision() == revision and not doc.isModified() and not drafts
    assert not doc.isUndoAvailable() and editor.toPlainText() == text
    assert editor.textCursor().atEnd() and editor.cursorRect().intersects(editor.viewport().rect())


def test_highlighted_draft_hit_test_during_initial_layout(editor, qtbot):
    text = "[[文字占位]]\n" + "中文日志🥕 0123456789 abcdefghijklmnopqrstuvwxyz\n" * 2500 + "末行"
    editor.restore_draft_text(text)
    editor.moveCursor(QTextCursor.MoveOperation.End)
    hit = editor.cursorForPosition(QPoint(4, 8))
    assert hit.block().isVisible() and hit.blockNumber() > 2450
    _settle(editor, qtbot)
    assert editor.cursorRect().intersects(editor.viewport().rect())


@pytest.mark.parametrize("at_top", [True, False])
def test_scroll_away_from_caret_and_resume_typing(editor, qtbot, at_top):
    text = _open(editor, qtbot)
    bar = editor.verticalScrollBar()
    bar.setValue(0 if at_top else bar.maximum() // 2)
    point = QPoint(2, 8)
    row = editor.cursorForPosition(point).blockNumber()
    for width in (710, 410, 865, 455):
        editor.resize(width, editor.height())
        assert editor.cursorForPosition(point).blockNumber() == row
    assert editor.textCursor().atEnd()
    anchor = editor.cursorForPosition(point)
    y = editor.cursorRect(anchor).top()
    _settle(editor, qtbot)
    assert abs(editor.cursorRect(anchor).top() - y) <= 1

    # 文末光标不在屏内时，立即输入也要跟到真实末行。
    editor.resize(600, editor.height())
    qtbot.keyClick(editor, Qt.Key.Key_X)
    assert editor.toPlainText() == text + "x"
    assert editor.cursorRect().intersects(editor.viewport().rect())
    _settle(editor, qtbot)
    assert editor.cursorRect().intersects(editor.viewport().rect())
    editor.undo()
    assert editor.toPlainText() == text


def test_middle_selection_and_multiline_edit_during_resize(editor, qtbot):
    text = _open(editor, qtbot)
    doc = editor.document()
    cursor = editor.textCursor()
    cursor.setPosition(doc.findBlockByNumber(910).position())
    cursor.setPosition(cursor.position() + 5, QTextCursor.MoveMode.KeepAnchor)
    editor.setTextCursor(cursor)
    editor.ensureCursorVisible()
    editor.resize(490, editor.height())
    assert not doc.begin().isVisible() and not doc.lastBlock().isVisible()
    assert editor.textCursor().selectedText() == "00910"
    editor.insertPlainText("修改🥕\n第二行")
    expected = text.replace("00910 开始", "修改🥕\n第二行 开始")
    assert editor.toPlainText() == expected
    editor.resize(620, editor.height())
    _settle(editor, qtbot)
    assert editor.cursorRect().intersects(editor.viewport().rect())
    assert editor.toPlainText() == expected
    editor.undo()
    assert editor.toPlainText() == text and not doc.isUndoAvailable()


def test_jump_and_change_draft_before_layout_finishes(editor, qtbot):
    _open(editor, qtbot)
    doc = editor.document()
    bar = editor.verticalScrollBar()
    bar.setValue(bar.maximum() // 2)
    editor.resize(520, editor.height())
    assert not doc.begin().isVisible()
    qtbot.keyClick(editor, Qt.Key.Key_Home, Qt.KeyboardModifier.ControlModifier)
    assert doc.begin().isVisible() and editor.textCursor().atStart()
    qtbot.keyClick(editor, Qt.Key.Key_End, Qt.KeyboardModifier.ControlModifier)
    assert editor.textCursor().atEnd() and editor.cursorRect().intersects(editor.viewport().rect())
    editor.setPlainText("已切换")
    qtbot.wait(50)
    assert not editor._draft_layout.isActive() and doc.begin().isVisible()
    assert editor.toPlainText() == "已切换"


def test_reflow_preserves_file_objects_and_undo(editor, qtbot):
    # 直接输入也需要保护，不能依赖回看历史时才创建的排版器。
    editor.setPlainText("正文 0123456789\n" * 800)
    editor.moveCursor(QTextCursor.MoveOperation.End)
    editor.insert_attachments(["项目.md"], notify=False)
    text = editor.toPlainText()
    doc = editor.document()
    assert doc.toRawText().count("\ufffc") == 1
    editor.resize(465, editor.height())
    assert not doc.begin().isVisible()
    _settle(editor, qtbot)
    assert doc.toRawText().count("\ufffc") == 1 and editor.toPlainText() == text
    editor.undo()
    assert "\ufffc" not in doc.toRawText()
