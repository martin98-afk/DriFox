"""用实际编辑器、补全列表和 Qt 事件验证连续输入及动效。"""

import pytest
from PyQt5.QtCore import QEvent, QSignalBlocker, Qt
from PyQt5.QtGui import QKeyEvent

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from plugins.qt_frontend.utils.motion import Animations
from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit
from plugins.qt_frontend.widgets.cards.floating.command_card import CommandCard, CommandItemWidget
from plugins.qt_frontend.widgets.cards.floating.file_mention_card import FileMentionCard


def _key(edit, key):
    event = QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier)
    edit.keyPressEvent(event)
    assert event.isAccepted()


def _commands(qtbot):
    edit = SendableTextEdit()
    card = CommandCard()
    qtbot.addWidget(edit)
    qtbot.addWidget(card)
    card._ui_cmds_version = UIPluginRegistry.get_instance().get_ui_commands_version()
    card._all_items_cache = [dict(name=name, type="command", description="") for name in ("alpha", "beta", "better")]
    card._cache_dirty = False
    card.resize(540, 300)
    edit._command_card_ref = card
    fired = []
    edit.slashTriggered.connect(fired.append)
    edit.slashTriggered.connect(card.show_card)
    return edit, card, fired


@pytest.mark.parametrize("confirm", [Qt.Key.Key_Tab, Qt.Key.Key_Return])
def test_command_confirmation_flushes_latest_query_once(qapp, qtbot, confirm):
    edit, card, fired = _commands(qtbot)
    chosen = []
    card.commandSelected.connect(lambda name, kind: chosen.append(name))
    edit.insertPlainText("/")
    assert edit._slash_throttle_timer.interval() == 0
    qapp.processEvents()
    assert fired == [""] and card.is_card_visible
    for char in "bet":
        edit.insertPlainText(char)
    assert fired == [""]
    _key(edit, confirm)
    assert chosen == ["beta"]
    assert fired == ["", "bet"] and not edit._slash_throttle_timer.isActive()


def test_escape_cancels_both_first_show_and_pending_refresh(qapp, qtbot):
    edit, card, fired = _commands(qtbot)
    edit.insertPlainText("/")
    _key(edit, Qt.Key.Key_Escape)
    qapp.processEvents()
    assert not fired and not card.is_card_visible
    edit.insertPlainText("b")
    qapp.processEvents()
    assert fired == ["b"] and card.is_card_visible
    edit.insertPlainText("e")
    _key(edit, Qt.Key.Key_Escape)
    assert not edit._slash_throttle_timer.isActive() and not card.is_card_visible


def test_empty_confirmation_never_sends_or_reopens(qapp, qtbot, monkeypatch):
    edit, card, fired = _commands(qtbot)
    sent = []
    monkeypatch.setattr(edit, "_on_enter_send", lambda: sent.append(True))
    edit.insertPlainText("/")
    qapp.processEvents()
    edit.insertPlainText("zzz")
    _key(edit, Qt.Key.Key_Return)
    assert fired == ["", "zzz"] and not sent
    assert not card.is_card_visible


def test_at_confirmation_filters_before_selecting(qtbot):
    edit = SendableTextEdit()
    card = FileMentionCard()
    qtbot.addWidget(edit)
    qtbot.addWidget(card)
    card._file_cache = [
        dict(type="file", name=name, path="/" + name, relative_path=name) for name in ("alpha.py", "beta.py")
    ]
    card._collect_session_items = lambda: []
    card._collect_mention_items = lambda: []
    edit.set_file_mention_card(card)
    card._visible = True
    card.show()
    edit.atTriggered.connect(card.load_items)
    chosen = []
    card.fileSelected.connect(chosen.append)
    edit.insertPlainText("@")
    _key(edit, Qt.Key.Key_End)
    edit.insertPlainText("alp")
    _key(edit, Qt.Key.Key_Tab)
    assert chosen == ["/alpha.py"]
    assert not edit._at_throttle_timer.isActive() and not card._filter_timer.isActive()


def test_command_rebind_clears_previous_highlight_and_hint(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    _, card, _ = _commands(qtbot)
    card.show_card("be")
    card.select_next()
    old = next(w for w in card._slot_widgets.values() if isinstance(w, CommandItemWidget) and w._selected)
    old._selection_anim.setCurrentTime(40)
    assert 0 < old._selection_level < 1 and old._enter.text()
    card.show_card("bet")
    assert old._selection_level == 0 and not old._enter.text() and not old._selection_anim.state()
    selected = [w for w in card._slot_widgets.values() if isinstance(w, CommandItemWidget) and w._selected]
    assert len(selected) == 1 and selected[0]._selection_level == 1


def test_plugin_refresh_includes_new_matches_for_same_query(qtbot, monkeypatch):
    from plugins.qt_frontend.widgets.cards.floating import command_card

    _, card, _ = _commands(qtbot)
    card.show_card("be")
    monkeypatch.setattr(
        command_card.command_parser.CommandManager.get_instance(),
        "get_all_commands",
        lambda: [
            dict(name="begin", type="command", description=""),
        ],
    )
    monkeypatch.setattr("plugins.foundation.utils.utils.get_local_skills", lambda **kwargs: [])
    card.refresh_if_visible()
    assert [item["name"] for item in card._filtered_items] == ["begin"]


def test_first_activation_only_renders_filtered_list_once(qtbot, monkeypatch):
    from types import SimpleNamespace
    from typing import cast
    from unittest.mock import Mock

    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    edit, card, _ = _commands(qtbot)
    manager = Mock()
    manager.show_card.side_effect = lambda *_: card.show_card()
    host = cast(
        OpenAIChatToolWindow,
        SimpleNamespace(_command_card=card, _card_manager=manager, _window_id="test", input_area=edit),
    )
    loads = []
    load = card.load_items

    def track(query, **kwargs):
        loads.append(query)
        load(query, **kwargs)

    monkeypatch.setattr(card, "load_items", track)
    OpenAIChatToolWindow._on_slash_triggered(host, "alpha")
    manager.show_card.assert_called_once_with("command", "test")
    assert loads == ["alpha"] and card.filtered_count == 1
    OpenAIChatToolWindow._on_slash_triggered(host, "alphaz")
    assert card.isHidden() and loads == ["alpha", "alphaz"]
    manager.hide_card.assert_called_once_with("command", "test")


def _model_choices(qtbot):
    from plugins.conversation_engine.core.commands.command_manager import CommandParameter

    card = CommandCard()
    qtbot.addWidget(card)
    card.resize(590, 420)
    card._data_provider = {
        "model_options": [{"value": f"model-{i:04d}", "description": f"说明 {i}"} for i in range(1500)]
    }
    card._detail_mode = card._detail_has_params = card._visible = True
    card._detail_cmd_name = "test"
    card._build_param_widgets([CommandParameter(name="--model=", description="选择模型", param_type="value")])
    card._scroll_area.hide()
    card._detail_container.show()
    card.show()
    card._switch_to_value_selection(card._param_widgets[0])
    return card


def test_value_rows_keep_absolute_selection_across_scroll_and_filter(qtbot, qapp):
    from plugins.qt_frontend.widgets.cards.floating.command_card import ITEM_HEIGHT, VIRTUAL_POOL_SIZE, ValueItemWidget

    card = _model_choices(qtbot)
    qapp.processEvents()
    pool = set(card._value_widgets)
    assert len(pool) == VIRTUAL_POOL_SIZE
    scroll = card._detail_value_scroll
    bar = scroll.verticalScrollBar()
    assert bar.maximum() == 1500 * ITEM_HEIGHT - scroll.viewport().height()
    for _ in range(91):
        card.select_next()
    for _ in range(4):
        card.select_prev()
    assert card._selected_value_index == 87
    assert [row.value for row in pool if row._selected] == ["model-0087"]
    assert bar.value() <= 87 * ITEM_HEIGHT < bar.value() + scroll.viewport().height()
    bar.setValue(bar.maximum())
    qapp.processEvents()
    last = card._value_widgets[-1]
    assert last.value == "model-1499" and last.y() == 1499 * ITEM_HEIGHT
    assert card._selected_value_entry() == ("model-0087", "说明 87")
    last.hovered.emit(last)
    assert card._selected_value_index == 1499 and last._selected
    assert card._desc_tooltip_label is not None
    assert card._desc_tooltip_label.text() == "说明 1499"
    card._refresh_value_list("1234")
    qapp.processEvents()
    assert bar.value() == 0 and card._value_widgets[0].y() == 0
    assert card._selected_value_entry() == ("model-1234", "说明 1234")
    card._refresh_value_list("none")
    assert card._selected_value_entry() == ("", "") and not card._value_widgets
    card._refresh_value_list("")
    qapp.processEvents()
    assert set(card.findChildren(ValueItemWidget)) == pool
    assert card._selected_value_entry()[0] == "model-0000"
    assert card._value_widgets[0]._selected
    bar.setValue(601 * ITEM_HEIGHT + 5)
    qapp.processEvents()
    row = next(w for w in pool if w.y() == 603 * ITEM_HEIGHT)
    chosen = []
    card.parameterValueSelected.connect(chosen.append)
    qtbot.mouseClick(row, Qt.MouseButton.LeftButton)
    assert chosen == ["model-0603"]


def test_value_confirmation_uses_logical_item_after_viewport_scroll(qtbot, qapp):
    card = _model_choices(qtbot)
    qapp.processEvents()
    card.select_next()
    scroll = card._detail_value_scroll.verticalScrollBar()
    scroll.setValue(scroll.maximum())
    chosen = []
    card.parameterValueSelected.connect(chosen.append)
    card.select_current()
    assert chosen == ["model-0001"]


def test_parameter_filter_flushes_before_tab(qtbot):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    card = _model_choices(qtbot)
    edit._command_card_ref = card
    with QSignalBlocker(edit):
        edit.insertPlainText("/test --model=1423")
    chosen = []
    card.parameterValueSelected.connect(chosen.append)
    edit._schedule_detail_sync()
    _key(edit, Qt.Key.Key_Tab)
    assert chosen == ["model-1423"]


def test_dismissed_mention_does_not_reopen_or_cancel_command(qtbot):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    card = FileMentionCard()
    qtbot.addWidget(card)
    edit.set_file_mention_card(card)
    card._visible = True
    edit._slash_trigger_pos = 0
    edit._at_trigger_pos = 5
    edit._apply_at_throttle("file")
    assert edit._at_throttle_timer.isActive()
    card.dismiss()
    assert not edit._at_throttle_timer.isActive()
    assert edit._slash_trigger_pos == 0


def test_command_hint_loads_only_requested_options_once(qtbot, monkeypatch):
    from types import SimpleNamespace
    from typing import cast
    from unittest.mock import Mock

    from plugins.conversation_engine.core.commands.command_manager import CommandManager, CommandParameter, CommandType
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    edit, card, _ = _commands(qtbot)
    command = "test-lazy-models"
    manager = Mock()
    manager.show_card.side_effect = lambda *_: card.show_card()
    models = Mock(return_value=["first", "second"])
    other = Mock(return_value=[])
    host = cast(
        OpenAIChatToolWindow,
        SimpleNamespace(
            _command_card=card,
            _card_manager=manager,
            _window_id="test",
            input_area=edit,
            _get_all_model_options_flat=models,
            _get_selectable_agent_names=other,
            _get_team_template_names=other,
            _get_plugin_names=other,
        ),
    )
    commands = CommandManager.get_instance()
    commands.register(
        command,
        CommandType.FUNCTION,
        parameters=[CommandParameter(name="--model=", param_type="value", description="选择模型")],
    )
    monkeypatch.setattr(card, "_refresh_data", Mock(side_effect=AssertionError("详情不应先展开命令列表")))
    try:
        OpenAIChatToolWindow._on_slash_show_hint(host, command, "command")
        assert card.is_card_visible and card.is_detail_mode
        models.assert_not_called()
        card._switch_to_value_selection(card._param_widgets[0])
        card._refresh_value_list("sec")
        models.assert_called_once_with()
        assert card._selected_value_entry() == ("second", "")
        card.dismiss()
        assert not card._value_entries and not card._data_provider
        OpenAIChatToolWindow._on_slash_show_hint(host, command, "command")
        card._switch_to_value_selection(card._param_widgets[0])
        assert models.call_count == 2
        other.assert_not_called()
    finally:
        commands.unregister(command)


@pytest.mark.parametrize("confirm", [Qt.Key.Key_Tab, Qt.Key.Key_Return])
def test_first_key_can_confirm_before_lazy_card_exists(qtbot, monkeypatch, confirm):
    edit, card, fired = _commands(qtbot)
    edit._command_card_ref = None
    edit.slashTriggered.connect(lambda _: edit.set_command_card(card))
    sent = []
    monkeypatch.setattr(edit, "_on_enter_send", lambda: sent.append(True))
    edit.insertPlainText("/alph")
    assert edit._get_card() is None
    _key(edit, confirm)
    assert not sent and fired == ["alph"]
    assert edit.toPlainText() == "/alpha "
    assert not edit._slash_throttle_timer.isActive()
