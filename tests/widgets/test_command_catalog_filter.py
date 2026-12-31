"""分类补全、混合置顶和跨类型重名下的候选与分区。"""

import pytest
from PyQt5.QtCore import Qt


def test_mixed_pin_and_type_filters(qapp, qtbot, monkeypatch):
    from plugins.qt_frontend.widgets.cards.floating import command_card as cards

    pins = {"command:normal", "command:ui", "skill:normal", "agent:ui", "prompt:ui"}
    monkeypatch.setattr(cards, "get_pinned_keys", pins.copy)
    card = cards.CommandCard()
    qtbot.addWidget(card)
    card._all_items = [
        {"type": kind, "name": name, "description": "工作区", "subtype": "ui_plugin" if name == "ui" else ""}
        for kind in ("command", "skill", "agent", "prompt")
        for name in ("normal", "ui", "other", "other2")
    ]
    for _ in range(2):
        card.load_items("")
        all_items = card._filtered_items.copy()
        assert len(all_items) == 16
        for query in ("#ui", "#cmd", "#skill", "#agent", "#prompt", "type:skill|type:ui", "#cmd #agent normal|工作区"):
            kinds, text = card._parse_type_filter(query)
            expected = [item for item in all_items if card._matches_type_filter(item, kinds)]
            card.load_items(query, incremental=True)
            assert card._filtered_items == expected
            assert card._group_starts == card._collect_group_starts()
            assert card._current_text_query == text
            assert card._divider_count == len(card._group_starts) - 1
        pins.clear()
    card.dismiss()


@pytest.fixture
def composer(qtbot, monkeypatch):
    from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit
    from plugins.qt_frontend.widgets.cards.floating import command_card as cards

    monkeypatch.setattr(cards, "get_pinned_keys", lambda: {"skill:tdd", "command:open"})
    edit = SendableTextEdit()
    card = cards.CommandCard()
    qtbot.addWidget(edit)
    qtbot.addWidget(card)
    card.resize(550, 320)
    edit.set_command_card(card)
    edit.slashTriggered.connect(card.show_card)
    monkeypatch.setattr(card, "_refresh_data", lambda: None)
    card._all_items = [
        dict(type="command", name="clear", description="清空"),
        dict(type="command", name="open", description="打开", subtype="ui_plugin"),
        dict(type="agent", name="review", description="审查"),
        dict(type="skill", name="alpha", description="规划"),
        dict(type="skill", name="tdd", description="测试驱动开发"),
        dict(type="prompt", name="weekly", description="周报"),
    ]
    yield edit, card
    card.dismiss()


@pytest.mark.parametrize(
    ("index", "prefix", "results"),
    [
        (0, "#skill", ["tdd", "alpha"]),
        (1, "#agent", ["review"]),
        (2, "#prompt", ["weekly"]),
        (3, "#ui", ["open"]),
        (4, "#cmd", ["open", "clear"]),
    ],
)
def test_category_picker_keyboard(composer, qtbot, index, prefix, results):
    edit, card = composer
    edit.insertPlainText("/#")
    qtbot.waitUntil(lambda: card.filtered_count == 5)
    assert [row["name"] for row in card._filtered_items] == ["#skill", "#agent", "#prompt", "#ui", "#cmd"]
    assert all(w._pin_btn.isHidden() for w in card._slot_widgets.values())
    assert card._group_starts == [0]
    with qtbot.assertNotEmitted(card.commandSelected):
        for _ in range(index):
            qtbot.keyClick(edit, Qt.Key_Down)
        qtbot.keyClick(edit, Qt.Key_Return)
    assert edit.toPlainText() == f"/{prefix} "
    assert not edit._command_mention_at(0)
    assert card.is_card_visible and not card.is_detail_mode
    assert [row["name"] for row in card._filtered_items] == results
    assert not edit._slash_throttle_timer.isActive()
    qtbot.keyClick(edit, Qt.Key_Escape)
    assert not card.is_card_visible
    assert edit.toPlainText() == f"/{prefix} "


def test_narrow_category_then_tab_twice(composer, qtbot):
    edit, card = composer
    edit.insertPlainText("/#sk")
    qtbot.keyClick(edit, Qt.Key_Tab)
    assert edit.toPlainText() == "/#skill "
    assert card._filtered_items[0]["name"] == "tdd"
    edit.insertPlainText("规划")
    qtbot.keyClick(edit, Qt.Key_Tab)
    assert edit.toPlainText() == "/alpha "
    assert edit.pop_card_selected_type("alpha") == "skill"


@pytest.mark.parametrize(
    ("typed", "index", "prefix", "first"),
    [("#", 3, "#ui", "open"), ("#sk", 0, "#skill", "tdd"), ("#技", 0, "#技能", "tdd")],
)
def test_pick_category_by_mouse_and_undo(composer, qtbot, typed, index, prefix, first):
    edit, card = composer
    edit.insertPlainText("/" + typed)
    qtbot.waitUntil(lambda: card._last_query == typed)
    original = list(card._filtered_items)
    qtbot.mouseClick(card._slot_widgets[index], Qt.LeftButton)
    assert edit.toPlainText() == f"/{prefix} "
    assert card._filtered_items[0]["name"] == first
    edit.undo()
    assert edit.toPlainText() == "/" + typed
    qtbot.waitUntil(lambda: card._filtered_items == original and card.is_card_visible)


@pytest.mark.parametrize("prefix", ["#技能", "type:skill", "type:skill|type:agent", "#SKILL"])
def test_typed_category_accepts_space_and_query(composer, qtbot, prefix):
    edit, card = composer
    edit.insertPlainText(f"/{prefix}")
    qtbot.waitUntil(lambda: card.is_card_visible)
    edit.insertPlainText(" tdd")
    qtbot.waitUntil(lambda: card.filtered_count == 1)
    assert card._filtered_items[0]["name"] == "tdd"
    assert card.is_card_visible and not card.is_detail_mode
