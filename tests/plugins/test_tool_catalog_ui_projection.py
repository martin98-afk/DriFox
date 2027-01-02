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


def test_desktop_catalog_owns_result_and_parameter_display_callbacks(catalog):
    registry, view = catalog
    calls = []

    def render(result, name, args, success):
        calls.append((result.content, result.diff, result.echarts, result.success, name, args, success))
        return "<div>local fixture</div>"

    assert _register(registry, "write", render=render,
                     preview=lambda args: f"写入 {args['path']}" if args.get("path") else "")
    assert view.preview_text("write", {"path": "a.txt"}) == "写入 a.txt"
    assert view.render_output("write", {"path": "a.txt"}, "full original", False, diff="-old\n+new") == (
        "<div>local fixture</div>"
    )
    assert calls == [("full original", "-old\n+new", None, True, "write", {"path": "a.txt"}, False)]
    assert view.render_output("missing", {}, "value", True) is None
    # The old broad constructor and raw callbacks are not part of desktop access.
    for name in ("get_preview", "get_render", "ToolResult", "StreamingLineCounter", "register", "clear"):
        assert not hasattr(view, name)
    from plugins.tool_backend.services.catalog import catalog as shared_catalog

    assert not hasattr(shared_catalog, "subscribe_reload_notice")
    assert not hasattr(shared_catalog, "render_output")

    args = {"_status": "loading", "_snapshot_lines": [10, 2], "path": "a.txt", "content": "short"}
    assert view.parameter_preview("write", args) == ("写入 a.txt中", 0, 10, 2, (10, 2))
    assert args["_snapshot_lines"] == [10, 2]
    assert view.parameter_preview("write", {"path": "a.txt", "content": "a\nb"}) == ("写入 a.txt中", 0, 2, 0, None)
    assert view.parameter_preview("write", {"path": "a.txt"}, previous_snapshot=(10, 2))[2:4] == (10, 2)
    assert view.parameter_preview("write", {"_args_len": 384}) == ("写入文件中", 0, 0, 0, None)
    assert view.is_parameter_placeholder("write", "写入文件中", 0)
    assert not view.is_parameter_placeholder("write", "写入 a.txt中", 0)
    assert view.parameter_preview("write", {"_args_len": 384}, completed=True)[0] is None
    assert view.parameter_preview("write", {"path": "a.txt"}, completed=True) == ("写入 a.txt", 8, 0, 0, None)
    assert view.parameter_preview("missing", {"q": "x"}, completed=True) == ('{"q":"x"}', 9, 0, 0, None)
    assert view.primary_result_image([{}, {"mime": "image/png", "data": "local"}, {"data": "later"}]) == {
        "mime": "image/png", "data": "local",
    }


def test_desktop_reload_notice_uses_watcher_event_without_exposing_watcher(catalog, monkeypatch):
    _, view = catalog
    from plugins.tool_backend.loaders import plugin_tool_loader

    seen = []

    class LocalWatcher:
        def on_tools_reloaded(self, listener):
            seen.append(listener)

    def callback():
        return None

    monkeypatch.setattr(plugin_tool_loader, "ensure_plugin_tool_watcher", lambda: None)
    assert not view.subscribe_reload_notice(callback)
    monkeypatch.setattr(plugin_tool_loader, "ensure_plugin_tool_watcher", LocalWatcher)
    assert view.subscribe_reload_notice(callback) is True
    assert seen == [callback]
    assert not hasattr(view, "ensure_plugin_tool_watcher")
