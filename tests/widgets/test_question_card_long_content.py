"""Exercise the shared question viewport with the real bottom-card container."""

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication, QVBoxLayout, QWidget

from plugins.qt_frontend.widgets.cards.card_container import BottomCardContainer
from plugins.qt_frontend.widgets.cards.floating.question_floating_widget import QuestionFloatingWidget


@pytest.mark.parametrize("width", [400, 900])
def test_long_question_scrolls_without_moving_actions(qtbot, width):
    win = QWidget()
    qtbot.addWidget(win)
    layout = QVBoxLayout(win)
    layout.addWidget(QWidget(), 1)
    container = BottomCardContainer()
    layout.addWidget(container)
    card = QuestionFloatingWidget()
    container.add_card("question", card)
    win.resize(width, 800)
    win.show()
    win.activateWindow()

    path = "C:/project/" + "x" * 180
    page = {
        "question": "请先阅读迁移说明，再选择适用的策略。\n" * 22,
        "options": [
            {"label": f"方案 {i + 1}", "description": "完整保留此选项的说明，包含风险和适用条件。" * 4}
            for i in range(12)
        ] + [{"label": "检查路径", "description": path}],
        "multiple": True,
    }
    card.show_question([page, {"question": "确认？", "options": ["是", "否"]}], preview_payload={})
    card.show()
    scroll = card._question_scroll
    bar = scroll.verticalScrollBar()
    qtbot.waitUntil(lambda: scroll.height() >= 450 and bar.maximum() > 0)
    assert win.width() == width
    assert card._question_label.height() >= card._question_label.heightForWidth(card._question_label.width())
    option_desc = card._option_widgets[-1]._desc_label
    assert option_desc.height() >= option_desc.heightForWidth(option_desc.width()) > option_desc.fontMetrics().height()
    assert not scroll.horizontalScrollBar().maximum()
    assert card._next_btn.isVisibleTo(win)
    edge_positions = card._header_widget.y(), card._footer_widget.y()
    assert card._footer_widget.geometry().bottom() < card.height()

    qtbot.waitUntil(lambda: QApplication.focusWidget() is card._next_btn)
    qtbot.keyClick(card._next_btn, Qt.Key_9)
    assert card._selected_indices() == [8]
    assert card._selection_label.text() == "已选 1 项"
    assert bar.value() > 0
    for _ in range(4):
        qtbot.keyClick(QApplication.focusWidget(), Qt.Key_Down)
    last = card._option_widgets[12]
    assert QApplication.focusWidget() is last
    qtbot.keyClick(last, Qt.Key_Space)
    assert card._selected_indices() == [8, 12]
    assert card._get_selected_options()[-1]["description"] == path
    assert card._selection_label.text() == "已选 2 项"
    viewport = scroll.viewport()
    assert viewport.rect().contains(last.mapTo(viewport, last.rect().center()))
    assert (card._header_widget.y(), card._footer_widget.y()) == edge_positions

    editor = card._custom_input_widget._text_edit
    editor.setFocus()
    qtbot.keyClicks(editor, "123")
    assert editor.toPlainText() == "123"
    assert card._selected_indices() == [8, 12]

    qtbot.mouseClick(card._next_btn, Qt.LeftButton)
    qtbot.waitUntil(lambda: scroll.height() < 260 and bar.maximum() == 0)
    qtbot.mouseClick(card._back_btn, Qt.LeftButton)
    qtbot.waitUntil(lambda: scroll.height() >= 450 and bar.maximum() > 0)
    assert bar.value() == 0
    assert card._selection_label.text() == "已选 2 项"
    assert card._custom_input_widget._text_edit.toPlainText() == "123"

    win.resize(width, 480)
    qtbot.waitUntil(lambda: 275 <= scroll.height() <= 300)
    assert win.size().height() == 480
    assert card._footer_widget.geometry().bottom() < card.height()
