"""Desktop command contracts must keep registry state and callbacks private."""

import pytest

from plugins.session_backend.core.commands import builtin_commands as commands
from plugins.session_backend.core.commands import command_manager as parser


@pytest.fixture
def manager(monkeypatch):
    current = parser.CommandManager()
    monkeypatch.setattr(parser.CommandManager, "_instance", current)
    monkeypatch.setattr(commands.FunctionCommandHandlers, "_handlers", {})
    return current


def test_detail_detaches_parameters_and_omits_prompt(manager):
    manager.register("x", parser.CommandType.PROMPT, prompt_text="private")
    manager.register("x", parser.CommandType.FUNCTION, parameters=[parser.CommandParameter("--a")])
    assert "private" not in repr(parser.detail("x", "prompt"))
    parser.detail("x", "command").parameters.clear()
    assert parser.detail("x", "command").parameters[0].name == "--a"


def test_replay_and_unload_preserve_other_types(manager):
    manager.register("x", parser.CommandType.PROMPT, shortcut="F1", source="plugin:external")
    assert commands.bind_ui_command("x", "test", "demo", False, False, {}) == ("external", False)
    assert commands.bind_ui_command("x", "test", "demo", True, False, {"x": "f1"}) == ("owned", True)
    assert commands.shortcut_plan()[1] == {"f1": ["x", "x"]}
    commands.unbind_ui_command("x", "demo")
    assert commands.shortcut_plan() == ([("x", "F1")], {})


def test_degraded_command_uses_function_body(manager):
    manager.register("x", parser.CommandType.PROMPT, prompt_text="other")
    manager.register("x", parser.CommandType.FUNCTION, prompt_text="fallback")
    assert parser.fallback_prompt("x", "") == "fallback"



def test_tray_observes_registered_clear_without_reinstating_default(manager):
    from plugins.qt_frontend.tray_manager import TrayManager

    manager.register("toggle-window", parser.CommandType.FUNCTION, shortcut="Ctrl+F12")
    assert TrayManager._read_hotkey_from_command() == "Ctrl+F12"
    manager.register("toggle-window", parser.CommandType.FUNCTION, shortcut="")
    assert TrayManager._read_hotkey_from_command() == ""
