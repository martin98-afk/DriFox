"""中段编辑的草稿快照与 Qt 实际文本、附件同步保持一致。"""

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QTextCursor
from PyQt5.QtWidgets import QTextEdit

from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit


def test_plain_draft_edit_and_undo(qtbot, monkeypatch):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    edit.setPlainText("中间正文\n" * 2000)
    drafts = []
    edit.draftTextChanged.connect(drafts.append)
    doc = edit.document()
    calls = []
    original = doc.toRawText

    def track():
        calls.append(True)
        return original()

    monkeypatch.setattr(doc, "toRawText", track)
    cursor = edit.textCursor()
    cursor.setPosition(5000)
    edit.setTextCursor(cursor)
    for extra in ("汉", "\n", "\u00a0", "\u2028", "尾"):
        edit.insertPlainText(extra)
        assert edit.toPlainText() == drafts[-1] == QTextEdit.toPlainText(edit)
    for key in (Qt.Key_Backspace, Qt.Key_Delete):
        qtbot.keyClick(edit, key)
        assert edit.toPlainText() == drafts[-1] == QTextEdit.toPlainText(edit)
    edit.undo()
    assert drafts[-1] == QTextEdit.toPlainText(edit)
    edit.redo()
    assert drafts[-1] == QTextEdit.toPlainText(edit)
    assert not calls

    # 下一次中段编辑不能按 Python 字符数解释前方代理对占用的两个 UTF-16 单元。
    edit.insertPlainText("🦊")
    assert edit.toPlainText() == drafts[-1] == QTextEdit.toPlainText(edit)
    edit.insertPlainText("再改")
    assert calls and edit.toPlainText() == drafts[-1] == QTextEdit.toPlainText(edit)


def test_edit_inside_placeholder_and_before_inline_object(qtbot):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    body = "正文\n" * 3000
    edit.setPlainText("[[资料.md]]" + body)
    removed = []
    edit.attachmentsRemoved.connect(removed.extend)
    cursor = edit.textCursor()
    cursor.setPosition(3)
    edit.setTextCursor(cursor)
    edit.insertPlainText("二")
    assert removed == ["资料.md"]
    assert edit.toPlainText() == "[[资二料.md]]" + body
    edit.convert_placeholders_to_mentions(["资二料.md"])
    edit.moveCursor(QTextCursor.Start)
    edit.insertPlainText("前")
    assert edit.toPlainText() == "前[[资二料.md]]" + body
    assert removed == ["资料.md"]
