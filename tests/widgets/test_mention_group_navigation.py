"""文件补全的跨组定位、键盘边界和目录反馈。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtWidgets import QTextEdit

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit
from plugins.qt_frontend.widgets.cards.floating.file_mention_card import ITEM_HEIGHT, FileMentionCard


def _card(qtbot):
    card = FileMentionCard()
    qtbot.addWidget(card)
    card._file_cache = [
        dict(type="file", name=f"foo{i}.py", path=f"/{i}", relative_path=f"src/foo{i}.py") for i in range(160)
    ]
    card._collect_mention_items = lambda: []
    card._collect_session_items = lambda: [
        dict(type="session", name=f"foo 会话{i}", path=f"session://{i}", relative_path=f"会话{i}") for i in range(80)
    ]
    card.resize(590, 420)
    card.show_card()
    return card


@pytest.mark.parametrize("budget", [None, 286])
def test_one_scroll_per_group_jump(qapp, qtbot, budget):
    card = _card(qtbot)
    card.set_completion_budget(budget)
    card.load_items("foo")
    card._flush_pending_filter()
    qapp.processEvents()
    bar = card._scroll_area.verticalScrollBar()
    positions = []
    bar.valueChanged.connect(positions.append)
    for delta, idx in ((1, card._group_starts[-1]), (-1, card._group_starts[0])):
        positions.clear()
        assert card.select_group(delta)
        assert positions == [(idx - int(budget is None)) * ITEM_HEIGHT]
        assert [row.item_data for row in card._item_widgets if row._selected] == [card._filtered_items[idx]]
    assert not card.select_group(-1) and positions == [0]


def test_mention_arrows_do_not_move_multiline_caret_at_edges(qtbot):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    edit.insertPlainText("第一行\n@foo\n第三行")
    cursor = edit.textCursor()
    cursor.setPosition(8)
    edit.setTextCursor(cursor)
    card = _card(qtbot)
    card.load_items("foo")
    edit.set_file_mention_card(card)
    for key in (Qt.Key_Up, Qt.Key_End, Qt.Key_Down):
        qtbot.keyClick(edit, key)
        assert edit.textCursor().position() == 8
    assert card._selected_index == len(card._filtered_items) - 1
    qtbot.keyClick(edit, Qt.Key_Escape)
    qtbot.keyClick(edit, Qt.Key_Up)
    assert edit.textCursor().position() < 8


@pytest.mark.parametrize("mods", [Qt.ShiftModifier, Qt.ControlModifier | Qt.ShiftModifier])
@pytest.mark.parametrize("key", [Qt.Key_Up, Qt.Key_Down])
def test_mention_selection_shortcuts_stay_in_editor(qtbot, key, mods):
    edit = SendableTextEdit()
    reference = QTextEdit()
    for widget in (edit, reference):
        qtbot.addWidget(widget)
        widget.resize(600, 120)
        widget.insertPlainText("第一行\n@foo\n第三行")
    card = _card(qtbot)
    card.load_items("foo")
    card._flush_pending_filter()
    edit.set_file_mention_card(card)
    history = []
    edit.historyUpRequested.connect(lambda: history.append("up"))
    edit.historyDownRequested.connect(lambda: history.append("down"))
    edge = card._group_starts[0] if key == Qt.Key_Up else len(card._filtered_items) - 1
    for index in (3, edge):
        assert card._commit_selection(index)
        for widget in (edit, reference):
            cursor = widget.textCursor()
            cursor.setPosition(8)
            widget.setTextCursor(cursor)
            qtbot.keyClick(widget, key, mods)
        actual, expected = edit.textCursor(), reference.textCursor()
        assert card._selected_index == index and not history
        assert (actual.anchor(), actual.position()) == (expected.anchor(), expected.position())


def test_file_completion_over_command_detail_handles_arrows_tab_and_escape(qtbot):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    edit.insertPlainText("/test @")
    card = _card(qtbot)
    card._file_cache = [dict(type="dir", name="src", path="/src", relative_path="src"), *card._file_cache]
    card.load_items("")
    edit.set_file_mention_card(card)
    edit._command_card_ref = detail = SimpleNamespace(
        is_card_visible=True, is_detail_mode=True, detail_cmd_name="test", select_next=Mock(), dismiss=Mock()
    )
    qtbot.keyClick(edit, Qt.Key_Down)
    detail.select_next.assert_not_called()
    qtbot.keyClick(edit, Qt.Key_Home)
    qtbot.keyClick(edit, Qt.Key_Tab)
    assert card._browse_rel == "src" and edit.toPlainText() == "/test @src/"
    qtbot.keyClick(edit, Qt.Key_Escape)
    assert card.is_card_visible and not card._browse_rel and edit.toPlainText() == "/test @"
    qtbot.keyClick(edit, Qt.Key_Escape)
    assert not card.is_card_visible
    detail.dismiss.assert_not_called()


def test_long_breadcrumb_keeps_target_and_reverses_hover(qapp, qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    card = _card(qtbot)
    card.resize(330, 420)
    name = "项目源码与配置" * 10
    card._enter_dir(f"{name}/child")
    card._flush_pending_filter()
    qapp.processEvents()
    assert card.width() == 330
    top, parent, child = card._crumb_labels[::2]
    assert "…" in parent.text() and parent.accessibleName() == name
    assert top.width() >= top.fontMetrics().horizontalAdvance("工作区")
    assert child.width() >= child.fontMetrics().horizontalAdvance("child") and child.geometry().right() < card.width()
    parent._hover.set_hovered(False, animate=False)
    initial = parent.grab().toImage()
    qapp.sendEvent(parent, QEvent(QEvent.Enter))
    parent._hover.setCurrentTime(40)
    value = parent._hover.progress
    assert 0 < value < 1 and parent.grab().toImage() != initial
    qapp.sendEvent(parent, QEvent(QEvent.Leave))
    assert parent._hover.startValue() == value

    other = "另一个目录"
    card._enter_dir(f"{other}/sub")
    assert card._crumb_labels[::2] == [top, parent, child]
    qtbot.mouseClick(parent, Qt.LeftButton)
    assert card._browse_rel == other and card._crumb_labels[::2] == [top, parent]
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    qapp.sendEvent(parent, QEvent(QEvent.Enter))
    assert not parent._hover.state() and parent._hover.progress == 1
    qtbot.mouseClick(top, Qt.LeftButton)
    assert not card._browse_rel and card._crumb_labels == [top]
    assert not parent._hover.state() and not parent._hover.progress
