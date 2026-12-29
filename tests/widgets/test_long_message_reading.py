"""长提问使用真实视口验证可见排版、查找坐标与复制。"""

import pytest
from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QTextCursor
from PyQt5.QtWidgets import QApplication, QPlainTextEdit

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.card_viewers import PlainTextViewer
from plugins.qt_frontend.widgets.message_search import highlight_user_text


def _viewer(qtbot):
    viewer = PlainTextViewer(initial_cap=610)
    qtbot.addWidget(viewer)
    viewer.show()
    QApplication.processEvents()
    return viewer


@pytest.mark.parametrize("multiline", [False, True])
def test_long_text_lays_out_only_visible_blocks_and_keeps_source(qtbot, multiline):
    viewer = _viewer(qtbot)
    unit = "工作区 🐾 校对日志 abcdefg" + ("\n" if multiline else " ")
    text = unit * 4000 + "最后一行"
    viewer.set_text(text)
    edit = viewer.text_edit
    assert isinstance(edit, QPlainTextEdit)
    for width in (460, 750, 326):
        viewer.set_width_cap(width)
        QApplication.processEvents()
        assert viewer.height() == viewer.MAX_HEIGHT and viewer.width() == width
        assert edit.verticalScrollBar().maximum() > 0 and edit.verticalScrollBar().value() == 0
        doc = edit.document()
        assert doc.blockCount() > 8 and doc.findBlockByNumber(doc.blockCount() // 2).layout().lineCount() == 0
        assert not edit.viewport().grab().isNull()
    assert viewer.get_plain_text() == edit.toPlainText() == text
    assert highlight_user_text(edit, "工作区", 3999) == 4000
    assert edit.cursorRect().intersects(edit.viewport().rect())
    assert highlight_user_text(edit, "最后一行", 0) == 1
    assert edit.cursorRect().intersects(edit.viewport().rect())
    assert edit.extraSelections()[0].cursor.selectedText() == "最后一行"
    edit.selectAll()
    edit.copy()
    assert QApplication.clipboard().text() == text
    viewer._copy_to_clipboard()
    assert QApplication.clipboard().text() == text
    viewer.set_text("新消息")
    assert viewer.height() < viewer.MAX_HEIGHT and viewer.text_edit.toPlainText() == "新消息"
    viewer.set_text("文档", [("文档", "项目.md")])
    assert viewer.text_edit.toPlainText() == "\ufffc"


def test_reading_across_virtual_wrap_preserves_graphemes_and_copy(qtbot):
    viewer = _viewer(qtbot)
    unit = "🥕e\u0301"
    text = unit * 12000
    viewer.set_text(text)
    edit = viewer.text_edit
    doc = edit.document()
    first = doc.begin()
    assert first.next().isValid() and first.text().endswith(unit) or (
        first.text().endswith("🥕") and first.next().text().startswith("e\u0301")
    )
    end = first.length() - 1
    cursor = edit.textCursor()
    cursor.setPosition(end - 4)
    cursor.setPosition(end + 5, QTextCursor.KeepAnchor)
    edit.setTextCursor(cursor)
    expected = text.encode("utf-16-le")[(end - 4) * 2 : (end + 4) * 2].decode("utf-16-le")
    edit.copy()
    assert QApplication.clipboard().text() == expected
    assert highlight_user_text(edit, expected, (end - 4) // 8) == text.count(expected)
    selected = next(s.cursor for s in edit.extraSelections() if s.format.background().color().name() == "#ffad42")
    edit.setTextCursor(selected)
    viewer._copy_to_clipboard()
    assert QApplication.clipboard().text() == expected
    viewer.append_chunk("追加 🐾")
    viewer.finish_streaming()
    assert edit.toPlainText() == viewer.get_plain_text() == text + "追加 🐾"
    assert highlight_user_text(edit, "追加", 0) == 1


def test_scroll_feedback_reverses_without_resizing(qtbot, monkeypatch):
    viewer = _viewer(qtbot)
    viewer.set_text("用户消息\n" * 45)
    edit = viewer.text_edit
    bar = edit.verticalScrollBar()
    qtbot.waitUntil(bar.isVisible)
    width = edit.viewport().width()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    QApplication.sendEvent(bar, QEvent(QEvent.Leave))
    qtbot.waitUntil(lambda: not bar.motion.state())
    QApplication.sendEvent(bar, QEvent(QEvent.Enter))
    bar.motion.setCurrentTime(bar.motion.duration() // 2)
    progress = bar.motion.progress
    assert 0 < progress < 1
    QApplication.sendEvent(bar, QEvent(QEvent.Leave))
    assert bar.motion.progress == progress
    viewer.hide()
    assert not bar.motion.state() and not bar.motion.progress
    viewer.show()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    QApplication.sendEvent(bar, QEvent(QEvent.Enter))
    assert not bar.motion.state() and bar.motion.progress == 1
    assert edit.viewport().width() == width and bar.orientation() == Qt.Vertical
