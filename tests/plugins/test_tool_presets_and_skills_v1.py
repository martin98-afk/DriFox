"""Versioned tool settings and slash command menu regressions."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


def test_skill_rows_are_project_scoped_and_do_not_export_implementations(monkeypatch):
    from plugins.extension_host.services import skill_catalog as catalog

    skill = {"name": "build", "path": "private", "content": "private", "description": "compile"}
    resources = Mock()
    resources.get_local_skills.return_value = [skill]
    resources.get_skill_by_name.return_value = skill
    monkeypatch.setattr(catalog, "base_resources", resources)
    enabled = []
    monkeypatch.setattr(
        catalog, "base_settings", lambda: SimpleNamespace(llm_enabled_skills=SimpleNamespace(value=enabled))
    )
    commands = [{"type": "command", "name": "build", "handler": object()}]
    rows = catalog.command_catalog_v1(commands, {"build": ""}, "/project")
    assert rows["version"] == 1
    assert [r["type"] for r in rows["rows"]] == ["command", "skill"]
    assert rows["rows"][0]["subtype"] == "ui_plugin"
    assert "private" not in json.dumps(rows)
    resources.get_local_skills.assert_called_once_with(project_dir="/project")
    assert catalog.skill_detail_v1("build", "/project")["option"] == "--enable"
    enabled.append("build")
    assert catalog.skill_detail_v1("build", "/project")["option"] == "--disable"
    resources.get_skill_by_name.assert_called_with("build", project_dir="/project")


def test_tool_card_applies_named_preset_only_in_the_current_window(monkeypatch, qapp):
    from plugins.tool_backend import dependencies
    from plugins.tool_backend.execution import tool_permission_controller as control
    from plugins.qt_frontend.widgets.cards.settings.tool_control_card import ToolControlCardFrame
    from plugins.qt_frontend.qt.info_bar import InfoBar

    preset = {"name": "review", "tools": {}, "permission": {"read": "ask", "bash": "deny"}}
    monkeypatch.setattr(dependencies, "agent_presets", lambda name=None: ["review"] if name is None else preset)
    monkeypatch.setattr(control, "get_all_tools", lambda: ["read", "bash"])
    monkeypatch.setattr(InfoBar, "success", Mock())
    first, other = control.ToolPermissionController(), control.ToolPermissionController()
    try:
        assert first.presets_v1() == {"version": 1, "names": ["review"]}
        before = other.get_toggles()
        preferences = first.get_user_toggles()
        view = SimpleNamespace(
            _controller=first, _template_combo=SimpleNamespace(itemData=lambda idx: "review"), window=lambda: None
        )
        ToolControlCardFrame._on_template_selected(view, 1)
        assert first.get_active_agent_name() == "review"
        assert first.get_tool_policy("read") == "ask" and first.get_tool_policy("bash") == "deny"
        assert first.get_user_toggles() == preferences
        assert other.get_toggles() == before and not other.is_agent_active()
        assert not first.apply_preset_v1("missing")["applied"]
        rules = Mock()
        rules.PermissionResolver.return_value.resolve.side_effect = ["allow", RuntimeError("unavailable")]
        monkeypatch.setattr(dependencies, "permission_rules", rules)
        with pytest.raises(RuntimeError):
            first.apply_preset_v1("review")
        assert first.get_toggles() == {"read": False, "bash": False}
        first.restore_user()
        assert not first.is_agent_active()
    finally:
        first.close()
        other.close()
