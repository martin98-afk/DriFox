"""分栏持续收窄时，Qt 的临时滚动范围不应把文末光标留在屏外。"""

from PyQt5.QtCore import QPoint
from PyQt5.QtGui import QTextCursor

from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit


def test_tail_stays_visible_when_long_rows_wrap_in_a_narrow_pane(qtbot, qapp):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    edit.resize(430, 60)
    edit.show()
    qapp.processEvents()
    text = "[[文字占位]]\n" + "中文日志🥕 0123456789 abcdefghijklmnopqrstuvwxyz\n" * 3000 + "最后一行"
    edit.setPlainText(text)
    edit.moveCursor(QTextCursor.End)
    qtbot.waitUntil(lambda: not edit._draft_layout.isActive(), timeout=6000)
    bar = edit.verticalScrollBar()
    viewport = edit.viewport()
    assert viewport is not None and bar is not None
    for width in range(410, 129, -20):
        edit.resize(width, edit.height())
        qapp.processEvents()
        assert edit.textCursor().atEnd() and edit.cursorRect().intersects(viewport.rect())
        assert bar.value() == bar.maximum()
        assert edit.cursorForPosition(QPoint(8, 12)).blockNumber() > 2900
    qtbot.waitUntil(lambda: not edit._draft_layout.isActive(), timeout=6000)
    assert edit.cursorRect().intersects(viewport.rect()) and bar.value() == bar.maximum()
    assert edit.toPlainText() == text
