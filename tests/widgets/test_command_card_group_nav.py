# -*- coding: utf-8 -*-
"""CommandCard PageUp/PageDown 类型分区跳转测试

分区与列表分隔线一致：置顶 / 内置命令 / UI 插件 / 技能 / 智能体。
"""

from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit
from plugins.qt_frontend.widgets.cards.floating.command_card import CommandCard
from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QKeyEvent


def _make_card(index: int = 0, pinned=()) -> CommandCard:
    card = CommandCard()
    card._filtered_items = [
        {"name": "cmd0", "type": "command", "description": ""},
        {"name": "cmd1", "type": "command", "description": ""},
        {"name": "cmd2", "type": "command", "description": ""},
        {"name": "ui0", "type": "command", "subtype": "ui_plugin", "description": ""},
        {"name": "ui1", "type": "command", "subtype": "ui_plugin", "description": ""},
        {"name": "skill0", "type": "skill", "description": ""},
        {"name": "skill1", "type": "skill", "description": ""},
        {"name": "agent0", "type": "agent", "description": ""},
        {"name": "agent1", "type": "agent", "description": ""},
    ]
    card._pinned_keys = set(pinned)
    card._selected_index = index
    card._update_selection = lambda *a, **k: None  # 桩：不碰真实 widget
    return card


def test_select_group_down_moves_to_next_section_head(qapp):
    card = _make_card(0)
    assert card.select_group(1) is True
    assert card._selected_index == 3
    assert card.select_group(1) is True
    assert card._selected_index == 5
    assert card.select_group(1) is True
    assert card._selected_index == 7
    assert card.select_group(1) is False


def test_select_group_up_returns_to_current_section_head(qapp):
    card = _make_card(8)
    assert card.select_group(-1) is True
    assert card._selected_index == 7
    assert card.select_group(-1) is True
    assert card._selected_index == 5


def test_select_group_up_from_first_section_returns_false(qapp):
    card = _make_card(0)
    assert card.select_group(-1) is False


def test_select_group_treats_pinned_as_own_section(qapp):
    card = _make_card(0, pinned={"skill:skill0"})
    # 首项为置顶区（即使类型是 skill），下一分区从内置命令开始
    card._filtered_items[0] = {"name": "skill0", "type": "skill", "description": ""}
    assert card.select_group(1) is True
    assert card._selected_index == 1


def test_select_group_scrolls_target_section_to_top(qapp):
    card = _make_card(0)
    card._virtual_slots = [("item", i, i * 36) for i in range(len(card._filtered_items))]
    sb = card._scroll_area.verticalScrollBar()
    sb.setRange(0, 1000)
    assert card.select_group(1) is True
    assert sb.value() == 3 * 36


def test_select_group_ignored_in_detail_mode(qapp):
    card = _make_card(0)
    card._detail_mode = True
    assert card.select_group(1) is False
    assert card._selected_index == 0


class _StubCommandCard:
    is_card_visible = True
    is_detail_mode = False

    def __init__(self):
        self.calls: list[int] = []

    def select_group(self, delta: int) -> bool:
        self.calls.append(delta)
        return True


def _press(editor, key):
    editor.keyPressEvent(QKeyEvent(QEvent.KeyPress, key, Qt.NoModifier))


def test_editor_dispatches_page_keys_to_command_card(qapp):
    editor = SendableTextEdit()
    card = _StubCommandCard()
    editor._command_card_ref = card
    _press(editor, Qt.Key_PageDown)
    _press(editor, Qt.Key_PageUp)
    assert card.calls == [1, -1]


def test_editor_does_not_steal_page_keys_in_detail_mode(qapp):
    editor = SendableTextEdit()
    card = _StubCommandCard()
    card.is_detail_mode = True
    editor._command_card_ref = card
    _press(editor, Qt.Key_PageDown)
    _press(editor, Qt.Key_PageUp)
    assert card.calls == []
