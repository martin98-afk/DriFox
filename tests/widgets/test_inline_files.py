"""输入框文件引用的命中、撤销、批量读取及绘制。"""

import pytest
from PyQt5.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt5.QtGui import QMouseEvent, QTextCharFormat, QTextCursor

from plugins.qt_frontend.utils.design_tokens import Animations, Colors
from plugins.qt_frontend.widgets.bottom_input_area import FileMentionObject, SendableTextEdit


def test_bulk_paths_remove_and_restore_without_per_file_cursors(qtbot, monkeypatch):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    edit.insertPlainText("前🦊\n\n")
    files = [f"目录{i}/同名.txt" for i in range(80)]
    edit.insert_attachments(files)
    edit.insertPlainText("\n第二段\n")
    edit.insert_attachments([files[-1]])
    edit.insert_assistant_mention("同事")
    edit.insertPlainText("正文")
    doc = edit.document()
    before = edit.toPlainText()
    calls = []
    find = doc.find
    monkeypatch.setattr(doc, "find", lambda *args: calls.append(args) or find(*args))
    assert edit.inline_file_paths() == files + [files[-1]]
    assert edit.remove_mention_objects(files[-1])
    assert edit.inline_file_paths() == files[:-1]
    assert edit.toPlainText().endswith("第二段\n@同事 正文")
    edit.undo()
    assert edit.inline_file_paths() == files + [files[-1]]
    assert edit.toPlainText() == before
    edit.redo()
    assert edit.inline_file_paths() == files[:-1]
    assert not calls


def test_inline_objects_keep_block_boundaries_and_true_paths(qtbot):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    edit.setHtml("<p>🚀&nbsp;A<br>B</p><table><tr><td>X</td><td>Y</td></tr></table>")
    cursor = edit.textCursor()
    cursor.movePosition(QTextCursor.End)
    cursor.insertText("\ufffc", QTextCharFormat())
    cursor.insertText("\ufffc", edit._make_mention_format("a.txt"))
    cursor.insertText("\n\n🦊\n", QTextCharFormat())
    cursor.insertText("\ufffc", edit._make_mention_format("b.txt"))
    assert edit.inline_file_paths() == ["a.txt", "b.txt"]
    assert edit.toPlainText() == "🚀\xa0A\u2028B\nX\nY\n\ufffc[[a.txt]]\n\n🦊\n[[b.txt]]"
    assert edit.remove_mention_objects("b.txt")
    assert edit.toPlainText().endswith("\ufffc[[a.txt]]\n\n🦊\n")


def test_short_draft_tail_keeps_expansion_and_font_size_invalidates_measurement(qtbot, monkeypatch):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    edit.insert_attachments(["资料.py", "报告.md"])
    doc = edit.document()
    reads = []
    raw = doc.toRawText
    monkeypatch.setattr(doc, "toRawText", lambda: reads.append(True) or raw())
    edit.insertPlainText("改🦊")
    qtbot.keyClick(edit, Qt.Key_Backspace)
    assert edit.toPlainText() == "[[资料.py]] [[报告.md]] 改"
    assert not reads

    pill = FileMentionObject()
    fmt = edit._make_mention_format("很长的文件名与扩展名.md")
    calls = []
    display = pill._display_name
    monkeypatch.setattr(pill, "_display_name", lambda *args: calls.append(1) or display(*args))
    size = pill.intrinsicSize(doc, 0, fmt)
    assert pill.intrinsicSize(doc, 8, fmt) == size and len(calls) == 1
    font = doc.defaultFont()
    font.setPixelSize(36)
    doc.setDefaultFont(font)
    bigger = pill.intrinsicSize(doc, 0, fmt)
    assert bigger.width() > size.width() and len(calls) == 2
    pill._MAX_TEXT_WIDTH = 70
    assert pill.intrinsicSize(doc, 0, fmt).width() < bigger.width() and len(calls) == 3


@pytest.mark.parametrize("background,accent", [("#fbfbfc", "#004ac5"), ("#252a31", "#6db3ff")])
def test_inline_file_hover_reverses_and_clears_on_edit(qapp, qtbot, monkeypatch, background, accent):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    edit.resize(580, 110)
    edit.insert_attachments(["报告.md", "第二份.py"])
    edit.insertPlainText("正文")
    edit.show()
    qapp.processEvents()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    monkeypatch.setattr(Colors, "refresh", lambda: None)
    monkeypatch.setattr(Colors, "TOOLBAR_BG", background)
    monkeypatch.setattr(Colors, "INPUT_FOCUS_BORDER", accent)
    view = edit.viewport()
    assert view.hasMouseTracking()
    initial = edit.cursorRect(QTextCursor(edit.document()))
    first = QPoint(initial.x() + 8, initial.center().y())
    second_cursor = QTextCursor(edit.document())
    second_cursor.setPosition(2)
    second = first + QPoint(edit.cursorRect(second_cursor).x() - initial.x(), 0)
    outside = QPoint(view.width() - 3, first.y())

    def move(point):
        qapp.sendEvent(view, QMouseEvent(QEvent.MouseMove, QPointF(point), Qt.NoButton, Qt.NoButton, Qt.NoModifier))

    def capture():
        return view.grab().toImage().copy(initial.x(), initial.top(), 60, initial.height())

    before = capture()
    move(first)
    motion = edit._file_mention_object.hover
    assert motion.index == 0 and motion.path == "报告.md"
    motion.setCurrentTime(40)
    level = motion.progress
    assert 0 < level < 1 and capture() != before
    assert edit.cursorRect(QTextCursor(edit.document())) == initial
    move(outside)
    assert motion.startValue() == level
    motion.setCurrentTime(15)
    reverse = motion.progress
    move(first)
    assert motion.startValue() == reverse
    move(second)
    assert motion.index == 2 and motion.path == "第二份.py"
    assert capture() == before
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    move(first)
    assert motion.progress == 1 and not motion.state()
    edit.insertPlainText("🌲")
    assert motion.index == -1 and not motion.state()
    move(first)
    qtbot.mousePress(view, Qt.LeftButton, pos=first)
    qapp.sendEvent(view, QMouseEvent(QEvent.MouseMove, QPointF(second), Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
    qtbot.mouseRelease(view, Qt.LeftButton, pos=second)
    assert motion.index == -1 and not motion.state()
    move(first)
    edit.hide()
    assert motion.index == -1 and not motion.state()


@pytest.mark.parametrize("px", [13, 16, 17, 22, 32])
def test_inline_filename_shares_text_baseline_and_line_height(qapp, px):
    """相同的下行字母和数字分别由正文、文件链接绘制，比较真实字形的上下边界。"""
    from PyQt5.QtGui import QImage, QPainter, QTextDocument

    doc = QTextDocument()
    font = doc.defaultFont()
    font.setPixelSize(px)
    doc.setDefaultFont(font)
    doc.setTextWidth(640)
    sample = "gy123"
    link = FileMentionObject(doc)
    fmt = SendableTextEdit._make_mention_format(sample)
    handler = doc.documentLayout()
    assert handler is not None
    handler.registerHandler(fmt.objectType(), link)
    doc.setPlainText(sample + "   发 ")
    height = doc.size().height()
    cursor = QTextCursor(doc)
    cursor.movePosition(QTextCursor.MoveOperation.End)
    cursor.insertText(chr(65532), fmt)
    assert doc.size().height() == height

    image = QImage(640, 128, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    doc.drawContents(painter)
    painter.end()

    def extent(left, right):
        rows = [y for y in range(int(height)) if any(image.pixelColor(x, y).alpha() > 12 for x in range(left, right))]
        return rows[0], rows[-1]

    layout = doc.firstBlock().layout()
    assert layout is not None
    line = layout.lineAt(0)
    margin = int(doc.documentMargin())
    width = int(line.cursorToX(len(sample) + 1)[0])
    right = margin + int(line.cursorToX(cursor.position())[0])
    assert extent(right - width, right) == pytest.approx(extent(margin, margin + width), abs=1)


def test_overwide_link_refits_after_resize_without_changing_content(qtbot):
    from plugins.qt_frontend.widgets.card_viewers import PlainTextViewer

    name = "real_time_nox_controller_运行记录和验证报告_2026.py"
    edit = SendableTextEdit()
    viewer = PlainTextViewer(initial_cap=258)
    for widget in (edit, viewer):
        qtbot.addWidget(widget)
        widget.show()
    edit.insert_attachments([name])
    viewer.set_text(name, segments=[(name, name)])

    def fits(area):
        doc, viewport = area.document(), area.viewport()
        return doc.size().width() <= viewport.width() + 1

    widths = []
    for width in (258, 840, 248):
        edit.resize(width, 120)
        viewer.set_width_cap(width)
        for area in (edit, viewer.text_edit):
            assert area is not None
            qtbot.waitUntil(lambda: fits(area))
        doc = edit.document()
        assert doc is not None
        layout = doc.firstBlock().layout()
        assert layout is not None
        widths.append(layout.lineAt(0).naturalTextWidth())
    assert widths[1] > max(widths[0], widths[2])
    assert viewer.get_plain_text() == name
    assert edit.toPlainText() == f"[[{name}]] "
