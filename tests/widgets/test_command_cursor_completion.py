"""命令补全只处理光标处的参数，重建列表后保持动态选项。"""

import pytest
from PyQt5.QtGui import QTextDocument

from plugins.qt_frontend.widgets.cards.floating.command_card import CommandCard
from plugins.session_backend.core.commands.command_manager import CommandManager, CommandParameter, CommandType


@pytest.fixture
def card(qtbot):
    card = CommandCard()
    qtbot.addWidget(card)
    manager = CommandManager.get_instance()
    name = "cursor-test"
    assert not manager.has_command(name)
    manager.register(
        name,
        CommandType.FUNCTION,
        parameters=[
            CommandParameter("--model=", param_type="value"),
            CommandParameter("--join=", param_type="value"),
            CommandParameter("--quiet"),
            CommandParameter("--verbose"),
        ],
    )
    try:
        card.show_command_detail(name, "command", {"model_options": ["alpha", "beta"], "agent_options": ["alice"]})
        yield card
    finally:
        manager.unregister(name)


def _sync(card, text, cursor=None):
    card.update_active_params(
        CommandManager.parse_active_params(text), text, cursor if cursor is not None else len(text)
    )


def test_completion_uses_cursor_not_last_or_first_match(card):
    text = "/cursor-test --model=alpha --join=alice --model=be"
    _sync(card, text)
    assert card._value_selection_param == "--model="
    assert card._selected_value_entry()[0] == "beta"
    _sync(card, text, text.index("alice") + 1)
    assert card._selected_value_entry()[0] == "alice"
    _sync(card, text, text.index("alpha") + 1)
    assert card._selected_value_entry()[0] == "alpha"
    _sync(card, text, text.index("--model"))
    assert not card._value_selection_mode


def test_previous_value_does_not_disable_prefix_filter(card):
    _sync(card, "/cursor-test --model=alpha --qu")
    assert [w.param_name for w in card._param_widgets if w.isVisible()] == ["--model=", "--quiet"]
    _sync(card, "/cursor-test --quiet explain")
    assert all(w.isVisible() for w in card._param_widgets)


def test_restoring_parameter_list_reselects_first_visible_item(card, qtbot):
    _sync(card, "/cursor-test --missing")
    assert card._detail_params_scroll.isHidden()
    _sync(card, "/cursor-test --qu")
    with qtbot.waitSignal(card.parameterSelected, timeout=100) as selected:
        card.select_current()
    assert selected.args == ["--quiet", "flag"]


def test_refresh_preserves_dynamic_options(card):
    card._refresh_detail_view()
    _sync(card, "/cursor-test --model=b")
    assert card._selected_value_entry()[0] == "beta"


def test_name_and_tooltip_highlight_only_original_characters(card, monkeypatch):
    card._reset_detail_mode()
    card._all_items = [dict(type="command", name="&amp", description='"quoted" & amp')]
    monkeypatch.setattr(card, "_refresh_data", lambda: None)
    card.show_card("amp")
    row = card._slot_widgets[0]
    for label, expected in ((row._name_label, "/&amp"), (card._desc_tooltip_label, '"quoted" & amp')):
        document = QTextDocument()
        document.setHtml(label.text())
        assert document.toPlainText() == expected
        assert ">amp</span>" in label.text()


def test_reload_without_matches_clears_height_and_visibility(card, monkeypatch):
    card._reset_detail_mode()
    card._all_items = [dict(type="command", name="previous", description="")]
    monkeypatch.setattr(card, "_refresh_data", lambda: None)
    card.show_card("prev")
    assert card.is_card_visible
    card._all_items = []
    card.refresh_if_visible()
    assert not card.is_card_visible and card.isHidden()
    assert card._card_target_height == 0


def test_first_bind_reuses_pin_snapshot(card, monkeypatch):
    from plugins.qt_frontend.widgets.cards.floating import command_card

    pins = []
    monkeypatch.setattr(command_card, "get_pinned_keys", lambda: pins.append(True) or {"command:x-1"})
    card._reset_detail_mode()
    card._all_items = [dict(type="command", name=f"x-{i}", description="") for i in range(120)]
    card.load_items("")
    card._scroll_area.verticalScrollBar().setValue(800)
    assert pins == [True]
    assert card._filtered_items[0]["name"] == "x-1"


def test_switching_same_name_to_prompt_updates_details(card, qtbot):
    CommandManager.get_instance().register("cursor-test", CommandType.PROMPT, description="提示词详情")
    card.show_command_detail("cursor-test", "prompt")
    assert card._detail_desc_label.text() == "提示词详情"
    assert not card._detail_has_params
    with qtbot.waitSignal(card.commandSelected, timeout=100) as selected:
        card.select_current()
    assert selected.args == ["cursor-test", "prompt"]


def test_reloading_function_preserves_command_type(card):
    manager = CommandManager.get_instance()
    manager.register("cursor-test", CommandType.PROMPT, description="提示词详情")
    manager.unregister_typed("cursor-test", CommandType.FUNCTION)
    manager.register("cursor-test", CommandType.FUNCTION, description="命令详情")
    card._refresh_detail_view()
    assert card._detail_desc_label.text() == "命令详情"
    assert card._detail_selected_type == "command"
