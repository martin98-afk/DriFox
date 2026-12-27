"""智能体团队的工具、入口和主会话提示共用一个开关。"""

import json
from importlib import import_module
from pathlib import Path
from unittest.mock import Mock

import pytest


PLUGINS = Path(__file__).resolve().parents[2] / "plugins"
TEAM = PLUGINS / "system-team"
TOOLS = {"team_manage", "team_send_message", "team_task", "team_review_permission"}


def test_team_setting_defaults_off():
    from plugins.extension_host.contracts.plugin_config import parse_config_schema

    manifest = json.loads((TEAM / ".drifox-plugin/plugin.json").read_text(encoding="utf-8"))
    schema = parse_config_schema("system-team", manifest.get("config_schema"))
    assert schema is not None
    field = schema.get_field("enabled")
    assert field.type == "bool" and field.default is False
    assert manifest["components"]["hooks"]
    assert {"plugin.config.read", "ui.events", "plugin.control"} <= set(manifest["capabilities"])


@pytest.mark.parametrize("enabled", [False, True])
def test_team_registration(monkeypatch, enabled):
    import drifox_zero.sdk as sdk

    callbacks = {}
    reload_plugin = Mock()
    capabilities = {
        "plugin.config.read": lambda key, default: {"enabled": enabled}.get(key, default),
        "ui.events": lambda: {"subscribe": callbacks.__setitem__},
        "plugin.control": lambda: {"reload": reload_plugin},
    }
    monkeypatch.setattr(sdk, "caps_for", lambda name, **kwargs: capabilities.get(name))
    tools, ui = Mock(), Mock()
    import_module("plugins.system-team.tools.team_tools").register(tools)
    import_module("plugins.system-team.ui").register_ui(ui)
    assert {call.args[0] for call in tools.register.call_args_list} == (TOOLS if enabled else set())
    assert ui.register_input_button.call_count == int(enabled)
    assert ui.register_slot_entry.call_count == int(enabled)
    ui.register_content_renderer.assert_called_once()
    change = callbacks["plugin.config.changed"]
    change({"plugin_name": "other", "key": "enabled"})
    change({"plugin_name": "system-team", "key": "other"})
    reload_plugin.assert_not_called()
    change({"plugin_name": "system-team", "key": "enabled"})
    reload_plugin.assert_called_once_with("system-team")


def test_team_prompt_follows_switch(monkeypatch):
    import drifox_zero.sdk as sdk

    global_hooks = (PLUGINS / "system-hooks/hooks/hooks.json").read_text(encoding="utf-8")
    assert "team_orchestration" not in global_hooks and "team_manage" not in global_hooks
    hooks = json.loads((TEAM / "hooks/hooks.json").read_text(encoding="utf-8"))["hooks"]
    config = {}
    monkeypatch.setattr(sdk, "caps_for", lambda cap, **kwargs: config.get)
    for event, matcher in (("BuildSystemPrompt", "primary"), ("SessionStart", "#team_member")):
        group, = hooks[event]
        assert group["matcher"] == matcher
        module, name = group["hooks"][0]["function"].split(":")
        hook = getattr(import_module(module, "plugins.system-team.hooks"), name)
        for enabled in (False, True, False):
            config["enabled"] = enabled
            result = hook(event, {"current_role": "primary", "is_team_member": event == "SessionStart"})
            if enabled:
                assert "team_manage" in result
            else:
                assert result == ""
