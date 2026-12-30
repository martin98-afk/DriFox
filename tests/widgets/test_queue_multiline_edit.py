"""排队消息长文编辑、队尾定位和悬停反馈。"""

import pytest
from PyQt5.QtCore import QEvent, QPoint, Qt
from PyQt5.QtGui import QFocusEvent
from PyQt5.QtWidgets import QPlainTextEdit

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.cards.floating.queue_message_card import QueueMessageCard


def _card(qtbot, qapp, entries):
    card = QueueMessageCard()
    qtbot.addWidget(card)
    card.resize(580, 200)
    card.set_entries(entries)
    card.show_card()
    qapp.processEvents()
    return card


@pytest.mark.parametrize("count", (1, 3, 4, 8))
def test_edit_last_row_and_restore_height(qtbot, qapp, count):
    text = "第一行\n第二行\n第三行\n第四行"
    entries = [{"id": str(i), "text": text} for i in range(count)]
    card = _card(qtbot, qapp, entries)
    bar = card._scroll.verticalScrollBar()
    assert bar is not None
    bar.setValue(bar.maximum())
    row = card._rows()[-1]
    height = card.heightForWidth(card.width())
    saved = []
    card.editRequested.connect(lambda *args: saved.append(args))
    card._begin_edit(row)
    qapp.processEvents()
    edit = card._editor
    assert isinstance(edit, QPlainTextEdit) and edit.textCursor().hasSelection()
    view = card._scroll.viewport()
    viewport = edit.viewport()
    assert view is not None and viewport is not None
    y = row.mapTo(view, QPoint()).y()
    assert 0 <= y <= view.height() - row.height()
    assert viewport.rect().contains(edit.cursorRect().center())
    assert card.sizeHint().height() == card.heightForWidth(card.width())
    assert card.heightForWidth(card.width()) <= height + 2 * card.ROW_H
    qtbot.keyClicks(edit, "replacement")
    qtbot.keyClick(edit, Qt.Key.Key_Escape)
    qapp.processEvents()
    assert card._editor is None and not saved
    assert row.height() == card.ROW_H and card.heightForWidth(card.width()) == height
    assert card._rows()[-1] is row


def test_multiline_keyboard_context_menu_and_focus_commit(qtbot, qapp):
    text = "第一段\xa0🦊\n第二段"
    card = _card(qtbot, qapp, [{"id": "a", "text": text}])
    card._begin_edit(card._rows()[0])
    edit = card._editor
    assert edit is not None
    qtbot.keyClick(edit, Qt.Key.Key_Right)
    qtbot.keyClick(edit, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
    qtbot.keyClicks(edit, "end")
    assert edit.text() == text + "\nend"
    qapp.sendEvent(edit, QFocusEvent(QEvent.Type.FocusOut, Qt.FocusReason.PopupFocusReason))
    assert card._editor is edit
    with qtbot.waitSignal(card.editRequested) as saved:
        qapp.sendEvent(edit, QFocusEvent(QEvent.Type.FocusOut, Qt.FocusReason.TabFocusReason))
    assert saved.args == ["a", text + "\nend"]
    assert card._editor is None


def test_multiline_undo_preserves_original_and_removal_does_not_save(qtbot, qapp):
    text = "甲\r\n乙\u2028丙"
    card = _card(qtbot, qapp, [{"id": "a", "text": text}])
    card._begin_edit(card._rows()[0])
    edit = card._editor
    assert edit is not None
    qtbot.keyClicks(edit, "temporary")
    edit.undo()
    assert edit.text() == text
    qtbot.keyClicks(edit, "replacement")
    saved = []
    card.editRequested.connect(lambda *args: saved.append(args))
    card.set_entries([])
    assert card.entry_count == 0 and card._editor is None and not saved


def test_queue_hover_reverses_without_shifting_actions(qtbot, qapp, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    card = _card(qtbot, qapp, [{"id": "a", "text": "稍后处理"}])
    row = card._rows()[0]
    if row._hover is not None:
        row._hover.set_hovered(False, animate=False)
    before = row.grab().toImage()
    geometry = row.geometry()
    qapp.sendEvent(row, QEvent(QEvent.Type.Enter))
    motion = row._hover
    motion.setCurrentTime(40)
    mid = motion.progress
    assert 0 < mid < 1 and before != row.grab().toImage()
    qapp.sendEvent(row, QEvent(QEvent.Type.Leave))
    assert motion.startValue() == mid and row.geometry() == geometry
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    qapp.sendEvent(row, QEvent(QEvent.Type.Enter))
    assert motion.progress == 1 and not motion.state()
    card.hide()
    assert motion.progress == 0
