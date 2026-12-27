"""完整窗口里验证命令、参数、模型选择与草稿回写。"""

from unittest.mock import Mock

import pytest
from PyQt5.QtCore import Qt


@pytest.mark.ui
@pytest.mark.parametrize("immediate", [True, False])
def test_command_parameter_confirmation_uses_latest_filter(ui_app, qtbot, monkeypatch, immediate):
    from plugins.conversation_engine.core.commands.command_manager import CommandManager, CommandParameter, CommandType
    from plugins.qt_frontend.widgets.cards.floating.command_card import VIRTUAL_POOL_SIZE

    host = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not host._initialization_in_progress, timeout=30000)
    host._create_new_session()
    edit = host.input_area
    commands = CommandManager.get_instance()
    name = "test-filter-models"
    assert not commands.has_command(name)
    models = Mock(return_value=[f"model-{i:04d}" for i in range(1500)])
    monkeypatch.setattr(host, "_get_all_model_options_flat", models)
    commands.register(
        name,
        CommandType.FUNCTION,
        parameters=[CommandParameter(name="--model=", param_type="value", description="选择模型")],
    )
    try:
        if hasattr(host, "_command_card"):
            host._command_card.invalidate_cache()
        edit.clear()
        edit.setFocus()
        if immediate:
            edit.insertPlainText("/" + name)
            qtbot.keyClick(edit, Qt.Key.Key_Tab)
            assert edit.toPlainText() == f"/{name} "
        else:
            qtbot.keyClicks(edit, "/" + name)
            qtbot.waitUntil(lambda: hasattr(host, "_command_card") and host._command_card.filtered_count == 1)
            qtbot.keyClick(edit, Qt.Key.Key_Tab)
        card = host._command_card
        qtbot.waitUntil(lambda: card.isVisible() and card.is_detail_mode)
        assert edit.toPlainText() == f"/{name} "
        models.assert_not_called()
        qtbot.keyClick(edit, Qt.Key.Key_Tab)
        qtbot.waitUntil(lambda: card._value_selection_mode and card._detail_value_scroll.isVisible())
        assert len(card._value_widgets) == VIRTUAL_POOL_SIZE
        qtbot.keyClicks(edit, "1423")
        qtbot.keyClick(edit, Qt.Key.Key_Tab)
        assert edit.toPlainText() == f"/{name} --model=model-1423 "
        qtbot.waitUntil(lambda: not edit._detail_sync_timer.isActive())
        assert not card._value_selection_mode
        models.assert_called_once_with()
    finally:
        edit.clear()
        host._on_slash_dismissed()
        commands.unregister(name)
        if hasattr(host, "_command_card"):
            host._command_card.invalidate_cache()
