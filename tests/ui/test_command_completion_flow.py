"""完整窗口里验证命令、参数、模型选择与草稿回写。"""

from unittest.mock import Mock

import pytest
from PyQt5.QtCore import Qt


@pytest.mark.ui
@pytest.mark.parametrize("immediate", [True, False])
def test_command_parameter_confirmation_uses_latest_filter(ui_app, qtbot, monkeypatch, immediate):
    from plugins.session_backend.core.commands.command_manager import CommandManager, CommandParameter, CommandType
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


@pytest.mark.ui
def test_grouped_skill_selection_keeps_slash_and_opens_parameters(ui_app, qtbot, monkeypatch):
    from types import SimpleNamespace

    from plugins.extension_host.services import skill_catalog
    from plugins.session_backend import dependencies as session_dependencies
    from plugins.qt_frontend.widgets.cards.floating import command_card

    host = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not host._initialization_in_progress, timeout=30000)
    host._create_new_session()
    edit = host.input_area
    entries = [
        {"name": name, "description": "样例技能", "plugin_name": "sample-tools", "display_name": label}
        for name, label in (("sample-a", "样例甲"), ("sample-b", "样例乙"))
    ]
    resources = SimpleNamespace(
        get_local_skills=lambda **_: entries,
        get_skill_by_name=lambda name, **_: next((row for row in entries if row["name"] == name), None),
    )
    monkeypatch.setattr(skill_catalog, "base_resources", resources)
    monkeypatch.setattr(session_dependencies, "base_resources", resources)
    monkeypatch.setattr(command_card, "get_pinned_keys", set)
    try:
        if hasattr(host, "_command_card"):
            host._command_card.invalidate_cache()
        edit.clear()
        edit.setFocus()
        edit.insertPlainText("/")
        qtbot.waitUntil(lambda: hasattr(host, "_command_card") and host._command_card.isVisible())
        card = host._command_card
        for _ in range(3):
            if card._filtered_items[card._selected_index]["type"] == "skill_group":
                break
            qtbot.keyClick(edit, Qt.Key_PageDown)
        assert card._filtered_items[card._selected_index]["name"] == "sample-tools"
        qtbot.keyClick(edit, Qt.Key_Return)
        assert card.isVisible() and edit.toPlainText() == "/"
        qtbot.keyClick(edit, Qt.Key_Down)
        qtbot.keyClick(edit, Qt.Key_Tab)
        qtbot.waitUntil(lambda: card.isVisible() and card.is_detail_mode)
        assert card.detail_cmd_name == "sample-a"
        assert edit.toPlainText() == "/sample-a "
        edit.clear()
        edit.insertPlainText("/样例乙")
        qtbot.keyClick(edit, Qt.Key_Tab)
        qtbot.waitUntil(lambda: card.is_detail_mode and card.detail_cmd_name == "sample-b")
        assert edit.toPlainText() == "/sample-b "
    finally:
        edit.clear()
        host._on_slash_dismissed()
        if hasattr(host, "_command_card"):
            host._command_card.invalidate_cache()


@pytest.mark.ui
def test_category_picker_then_command_in_full_window(ui_app, qtbot):
    from plugins.session_backend.core.commands.command_manager import CommandManager, CommandType

    host = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not host._initialization_in_progress, timeout=30000)
    host._create_new_session()
    edit = host.input_area
    commands = CommandManager.get_instance()
    name = "test-category-confirm"
    commands.register(name, CommandType.FUNCTION, description="分类补全测试")
    try:
        if hasattr(host, "_command_card"):
            host._command_card.invalidate_cache()
        edit.clear()
        edit.setFocus()
        edit.insertPlainText("/#")
        qtbot.waitUntil(lambda: hasattr(host, "_command_card") and host._command_card.filtered_count == 5)
        card = host._command_card
        assert card.isVisible()
        edit.insertPlainText("c")
        qtbot.keyClick(edit, Qt.Key_Tab)
        assert edit.toPlainText() == "/#cmd "
        assert card.isVisible() and not card.is_detail_mode
        assert all(row["type"] == "command" for row in card._filtered_items)
        edit.insertPlainText(name)
        qtbot.keyClick(edit, Qt.Key_Tab)
        assert edit.toPlainText() == f"/{name} "
    finally:
        edit.clear()
        host._on_slash_dismissed()
        commands.unregister(name)
        if hasattr(host, "_command_card"):
            host._command_card.invalidate_cache()
