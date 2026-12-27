"""操作中断、复用和焦点变化时，提问与排队消息不能跳动或重置草稿。"""

from PyQt5.QtCore import Qt
from PyQt5.QtTest import QSignalSpy, QTest
from PyQt5.QtWidgets import QLabel

from plugins.qt_frontend.utils.motion import Animations
from plugins.qt_frontend.widgets.cards.floating.question_floating_widget import QuestionFloatingWidget
from plugins.qt_frontend.widgets.cards.floating.queue_message_card import QueueMessageCard


def _show_panel(qtbot, questions):
    panel = QuestionFloatingWidget()
    qtbot.addWidget(panel)
    panel.resize(580, 600)
    panel.show_question(questions)
    panel.show()
    qtbot.waitUntil(lambda: not panel._custom_input_widget._measure_timer.isActive())
    return panel


def test_option_can_reverse_mid_flight_without_shifting_text(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    panel = _show_panel(qtbot, [{"question": "测试", "options": ["甲", "乙"]}])
    first, second = panel._option_widgets
    title = first._title_label
    before = title.geometry()
    first.setFocus(Qt.TabFocusReason)
    QTest.keyClick(first, Qt.Key_Space)
    motion = first._motion
    assert first._selected and motion.state()
    motion.setCurrentTime(motion.duration() // 3)
    mid = first._strength
    assert 0 < mid < 1 and not first.grab().isNull()
    QTest.keyClick(panel, Qt.Key_2)
    assert not first._selected and second._selected
    assert motion is first._motion and motion.startValue() == mid
    motion.setCurrentTime(motion.duration())
    assert first._strength == motion.endValue() and title.geometry() == before
    panel.hide()
    assert not second._motion.state() and second._strength == 1


def test_reduced_motion_and_theme_refresh_preserve_state(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    panel = _show_panel(qtbot, [{"question": "测试", "multiple": True, "options": ["甲", "乙"]}])
    option = panel._option_widgets[0]
    custom = panel._custom_input_widget
    edit = custom._text_edit
    assert not edit.verticalScrollBar().maximum()
    QTest.keyClick(option, Qt.Key_Space)
    edit.setFocus()
    edit.insertPlainText("第二项草稿")
    edit.selectAll()
    panel.refresh_style()
    assert edit.textCursor().selectedText() == "第二项草稿"
    assert option.isChecked() and option._strength == 1 and option._motion is None
    assert custom._active and custom._motion is None
    assert option._title_label.x() == custom._title_label.x()
    assert panel.snapshot()["answers"] == {0: "【甲】；第二项草稿"}


def test_paging_reuses_input_without_inheriting_previous_answer(qtbot):
    panel = _show_panel(
        qtbot,
        [
            {"question": "第一页", "options": ["A", "AB", "AB"]},
            {"question": "第二页", "options": ["甲"]},
            {"question": "第三页", "multiple": True, "options": ["丙", "丁"]},
        ],
    )
    draft = "原文【AB】；【A】"
    original = panel._custom_input_widget
    original._text_edit.insertPlainText(draft)
    panel._select_option_by_digit(3)
    panel._on_next()
    assert panel._custom_input_widget is original
    assert not original._active and not original.get_text() and not original._text_edit.document().isUndoAvailable()
    assert not panel._get_selected_options()
    original._text_edit.insertPlainText("甲【说明】")
    panel._on_next()
    panel._select_option_by_digit(2)
    panel._on_back()
    assert not panel._get_selected_options()
    assert panel._get_custom_input_text() == "甲【说明】"
    panel._on_back()
    assert [w._selected for w in panel._option_widgets] == [False, False, True]
    assert panel._custom_input_widget.get_text() == draft and not panel._get_custom_input_text()
    panel.hide()
    assert panel.snapshot()["answers"] == {0: "【AB】", 1: "甲【说明】", 2: "【丁】"}


def test_reused_input_shrinks_then_restores_unchecked_draft(qtbot):
    panel = _show_panel(qtbot, [{"question": "第一页", "options": ["甲"]}, {"question": "第二页"}])
    custom = panel._custom_input_widget
    edit = custom._text_edit
    height = edit.height()
    edit.insertPlainText("多行草稿\n" * 24)
    panel._select_option_by_digit(1)
    qtbot.waitUntil(lambda: edit.height() == custom.MAX_INPUT_HEIGHT)
    panel._on_next()
    qtbot.waitUntil(lambda: edit.height() == height)
    assert not edit.toPlainText() and not edit.verticalScrollBar().maximum()
    panel._on_back()
    qtbot.waitUntil(lambda: edit.height() == custom.MAX_INPUT_HEIGHT)
    assert not custom._active and panel.snapshot()["answers"] == {0: "【甲】"}


def test_edit_queue_while_reordering_and_receiving_updates(qtbot, qapp):
    card = QueueMessageCard()
    qtbot.addWidget(card)
    entries = [{"id": str(i), "text": "排队" + str(i)} for i in range(5)]
    card.set_entries(entries)
    card.show_card()
    qapp.processEvents()
    row = card._rows()[1]
    changes = QSignalSpy(card.heightChanged)
    edits = QSignalSpy(card.editRequested)
    card._begin_edit(row)
    edit = card._editor
    edit.setText("这是草稿")
    edit.setSelection(1, 2)
    card.set_entries(list(entries))
    entries[0], entries[1] = entries[1], entries[0]
    entries[0]["text"] = "队列更新"
    card.set_entries(entries)
    qapp.processEvents()
    assert card._rows()[0] is row and len(changes) == 0
    assert card._editor is edit and edit.selectedText() == "是草"
    QTest.keyClick(edit, Qt.Key_Escape)
    assert len(edits) == 0 and card._editor is None
    assert row.findChild(QLabel, "queueRowText").toolTip() == "队列更新"
    card.set_entries(entries[:-1])
    assert len(changes) == 1
    card._begin_edit(row)
    assert card._editor.text() == "队列更新"
    card._editor.setText("   ")
    QTest.keyClick(card._editor, Qt.Key_Return)
    assert not edits and not card._editor


def test_long_queue_edit_keeps_entire_text(qtbot):
    card = QueueMessageCard()
    qtbot.addWidget(card)
    text = "多行草稿\n" * 6800 + "最后一行"
    card.set_entries([{"id": "long", "text": text}])
    card.show_card()
    card._begin_edit(card._rows()[0])
    assert card._editor.text() == text
    with qtbot.waitSignal(card.editRequested, timeout=1000) as saved:
        QTest.keyClick(card._editor, Qt.Key_Return)
    assert saved.args == ["long", text]
