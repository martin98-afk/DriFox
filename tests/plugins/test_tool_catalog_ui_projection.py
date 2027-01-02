"""Presentation and component statistics are projected in the tool domain."""

import json

import pytest

from plugins.qt_frontend import dependencies
from plugins.tool_backend import toolkit
from plugins.tool_backend.toolkit.registry import ToolRegistry


@pytest.fixture
def catalog(monkeypatch):
    registry = ToolRegistry()
    monkeypatch.setattr(ToolRegistry, "_instance", registry)
    monkeypatch.setattr(toolkit, "_ensure_plugin_tools_loaded", lambda: None)
    return registry, dependencies.tools_registry()


def _register(registry, name, **kwargs):
    return registry.register(
        name, {"type": "function", "function": {"name": name, "parameters": {"type": "object"}}},
        source="plugin:sample", danger="safe", **kwargs,
    )


def test_plugin_usage_returns_counts_and_preserves_main_visibility(catalog):
    registry, view = catalog
    assert _register(registry, "lookup", metadata={"internal_secret": "not for UI"})
    assert _register(registry, "send_parent")
    usage = view.plugin_usage({"sample", "other"})
    assert set(usage) == {"sample", "other"}
    assert usage["sample"][0] > 0
    assert usage["sample"][1:] == (2, 1)
    assert usage["other"] == (0, 0, 0)
    assert "internal_secret" not in json.dumps(usage)
    registry.unregister("lookup")
    assert view.plugin_usage({"sample"}) == {"sample": (0, 1, 0)}
    assert usage["sample"][1:] == (2, 1)


def test_presentation_flags_resolve_aliases_without_leaking_metadata(catalog):
    registry, view = catalog
    assert _register(
        registry, "sample", aliases=["LegacySample"], render_mode="inline", icon="static",
        metadata={"subagent_task": True, "reconstruct_diff": True, "internal_secret": "not for UI",
                  "operation_icons": {"read": "custom"}},
    )
    old = view.presentation("LegacySample")
    assert old == {"native_name": "sample", "registered": True, "subagent_task": True,
                   "reconstruct_diff": True, "render_mode": ""}
    assert view.presentation("sample")["render_mode"] == "inline"
    assert view.icon_for("sample", "read") == "custom"
    assert view.icon_for("sample", "other") == "static"
    assert view.icon_for("sample") == "static"
    registry.unregister("sample")
    assert view.icon_for("sample") == "工具"
    assert view.presentation("LegacySample") == {
        "native_name": "LegacySample", "registered": False, "subagent_task": False,
        "reconstruct_diff": False, "render_mode": "",
    }
    assert old["subagent_task"] is True
