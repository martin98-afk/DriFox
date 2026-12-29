"""实际输入托盘中的队尾编辑与消息提交。"""

import pytest
from PyQt5.QtCore import Qt

from plugins.qt_frontend.qt.controls import TransparentToolButton


@pytest.mark.ui
def test_multiline_queue_tail_edit(ui_app, qtbot, ui_capture):
    window = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=25000)
    saved = window._pending_message_queue
    card = window._queue_message_card
    text = "比较下列结果\n第一项\n第二项\n请检查"
    entries = [{"id": f"edit-{i}", "text": text, "session_id": window._current_session_id} for i in range(4)]
    try:
        window._pending_message_queue = entries
        window._refresh_queue_card()
        qtbot.waitUntil(lambda: card.isVisible() and card.entry_count == 4, timeout=5000)
        row = card._rows()[-1]
        edit = next(b for b in row.findChildren(TransparentToolButton) if b.toolTip() == "编辑消息")
        qtbot.waitUntil(lambda: not edit.visibleRegion().isEmpty())
        qtbot.mouseClick(edit, Qt.MouseButton.LeftButton)
        editor = card._editor
        assert editor is not None
        qtbot.waitUntil(lambda: editor.visibleRegion().boundingRect().height() == editor.height())
        ui_capture(card, "queue-multiline")
        qtbot.keyClick(editor, Qt.Key.Key_Right)
        qtbot.keyClicks(editor, " abc")
        qtbot.keyClick(editor, Qt.Key.Key_Return)
        assert card._editor is None and row.height() == card.ROW_H
        assert [e["text"] for e in entries] == [text] * 3 + [text + " abc"]
    finally:
        window._pending_message_queue = saved
        window._refresh_queue_card()
