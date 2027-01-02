"""能力管理的加载偏好应只影响主对话的新快照。"""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.tool_backend.toolkit.tool_loading import conversation_tools, project_tools


def _schemas(*names):
    return [{"type": "function", "function": {"name": name, "description": "原文"}} for name in names]


def _config(mode="auto", pins=()):
    return SimpleNamespace(
        tool_loading=SimpleNamespace(value=mode),
        pinned_tools=SimpleNamespace(value=list(pins)),
        mcp_enabled=SimpleNamespace(value=True),
    )


def test_discovery_keeps_order_and_does_not_advertise_servers():
    schemas = _schemas(
        "read", "tool_search", "wiki", "mcp__docs__create", "calendar", "tool_execute", "mcp__docs__list"
    )
    before = deepcopy(schemas)
    result = project_tools(schemas, _config(pins=["calendar", "missing"]))
    assert [s["function"]["name"] for s in result] == ["read", "tool_search", "calendar", "tool_execute"]
    description = result[1]["function"]["description"]
    assert description == "原文"
    assert schemas == before


@pytest.mark.parametrize("names", [(), ("tool_search",), ("tool_execute",), ("tool_search", "tool_execute")])
def test_respects_filtered_tools_and_falls_back_when_discovery_unavailable(names):
    schemas = _schemas(*names, "docs", "mcp__clock__time")
    assert project_tools(schemas, _config("full")) == schemas
    if len(names) < 2:
        assert project_tools(schemas, _config()) == schemas
    assert project_tools([], _config(pins=["read"])) == []


def test_snapshot_never_looks_up_lazy_servers(monkeypatch):
    cfg = _config()
    pm = Mock()
    pm.get_mcp_servers.return_value = [
        {"name": "wiki", "enabled": False, "onDemand": True, "url": "private-value"},
        {"name": "blocked", "enabled": False},
    ]
    monkeypatch.setattr("plugins.foundation.utils.config.Settings.get_instance", lambda: cfg)
    monkeypatch.setattr("plugins.extension_host.managers.plugin_manager.PluginManager.get_instance", lambda: pm)
    schemas = _schemas("tool_search", "tool_execute", "mcp_manage")
    hint = conversation_tools(schemas)[0]["function"]["description"]
    assert hint == "原文"
    assert conversation_tools(schemas[:2]) == schemas[:2]
    cfg.mcp_enabled.value = False
    assert conversation_tools(schemas) == schemas
    pm.get_mcp_servers.assert_not_called()


def test_cache_follows_registry_replacement_at_equal_version(monkeypatch):
    import plugins.tool_backend.toolkit as tools

    monkeypatch.setattr(tools, "_ensure_plugin_tools_loaded", lambda: None)
    for key in ("_CACHE_RESULT", "_CACHE_TIMESTAMP", "_CACHE_VERSION", "_CACHE_AGENT_REF", "_CACHE_REGISTRY_REF"):
        monkeypatch.setattr(tools, key, None)
    previous = tools.ToolRegistry()
    current = tools.ToolRegistry()
    for reg, name in ((previous, "previous"), (current, "current")):
        schema = _schemas(name)[0]
        schema["function"]["parameters"] = {"type": "object", "properties": {}}
        reg.register(name, schema, source="plugin:test", danger="safe")
    assert previous.version() == current.version()
    monkeypatch.setattr(tools.ToolRegistry, "_instance", previous)
    assert tools.get_builtin_tools_schema() == previous.schemas()
    monkeypatch.setattr(tools.ToolRegistry, "_instance", current)
    assert tools.get_builtin_tools_schema() == current.schemas()


def test_cached_registry_does_not_freeze_mcp_across_sessions(monkeypatch):
    import plugins.tool_backend.toolkit as tools

    reg = Mock()
    reg.schemas.return_value = _schemas("read")
    reg.list.return_value = []
    reg.apply_schema_filters.side_effect = lambda schemas, _: schemas
    monkeypatch.setattr(tools.ToolRegistry, "get_instance", lambda: reg)
    monkeypatch.setattr(tools, "_ensure_plugin_tools_loaded", lambda: None)
    for key in ("_CACHE_RESULT", "_CACHE_TIMESTAMP", "_CACHE_VERSION", "_CACHE_AGENT_REF", "_CACHE_REGISTRY_REF"):
        monkeypatch.setattr(tools, key, None)
    bt = Mock()
    bt.mcp_manager.get_tool_schemas.side_effect = [_schemas("mcp__clock__time"), []]
    assert len(tools.get_builtin_tools_schema(builtin_tools=bt)) == 2
    assert tools.get_builtin_tools_schema(builtin_tools=bt) == _schemas("read")
    reg.schemas.assert_called_once()


def test_ui_snapshot_keeps_mode_until_new_session(monkeypatch):
    from plugins.session_backend.core.engines.ui.engine import UIEngine

    cfg = _config()
    monkeypatch.setattr("plugins.foundation.utils.config.Settings.get_instance", lambda: cfg)
    engine = UIEngine.__new__(UIEngine)
    engine._tools_snapshot_key = lambda sid: (sid,)
    engine._current_agent = "build"
    schemas = _schemas("read", "tool_search", "tool_execute", "wiki")
    engine._aggregate_tools = lambda sid: schemas
    first = engine.get_session_tools_schema("one")
    assert len(first) == 3
    cfg.tool_loading.value = "full"
    assert engine.get_session_tools_schema("one") == first
    assert engine.get_session_tools_schema("two") == schemas
    assert engine.get_session_tools_schema("one") == first
    for i in range(8):
        engine.get_session_tools_schema(f"later-{i}")
    assert engine.get_session_tools_schema("one") == schemas


def test_search_schema_does_not_include_deferred_descriptions():
    schemas = _schemas("tool_search", "tool_execute", "crm", *(f"extra_{i}" for i in range(60)))
    schemas[2]["function"]["description"] = "查工单\n第二行不加载"
    desc = project_tools(schemas, _config())[0]["function"]["description"]
    assert desc == "原文"


def test_settings_are_direct_by_default_without_changing_other_schemas():
    schemas = _schemas("tool_search", "tool_execute", "read", "drifox_settings", "manage_settings", "drifox_ui")
    before = deepcopy(schemas)
    cfg = _config()
    cfg.ai_capability_management = SimpleNamespace(value=True)
    assert project_tools(schemas, cfg) == schemas[:4]
    assert project_tools(schemas[:3], cfg) == schemas[:3]
    assert project_tools(schemas, cfg, direct_names={"tool_search", "tool_execute"}) == schemas[:2]
    assert schemas == before


def test_large_catalog_keeps_the_same_initial_snapshot():
    def snapshot(count):
        schemas = _schemas("tool_search", "tool_execute", "mcp_manage", *(f"extra{i:06d}" for i in range(count)))
        return project_tools(schemas, _config())

    assert snapshot(100) == snapshot(10000)


def test_budget_uses_frozen_settings_and_recovers_on_a_larger_model(monkeypatch):
    from plugins.session_backend.core.engines.ui.engine import UIEngine
    from plugins.foundation.infra.token_estimator import count_tools_tokens

    cfg = _config(pins=["calendar"])
    monkeypatch.setattr("plugins.foundation.utils.config.Settings.get_instance", lambda: cfg)
    engine = UIEngine.__new__(UIEngine)
    engine._tools_snapshot_key = lambda sid: (sid,)
    engine._current_agent = "build"
    schemas = _schemas("read", "tool_search", "tool_execute", "calendar", "bash", "skill", "websearch")
    schemas[4]["function"]["description"] = " command" * 5000
    engine._aggregate_tools = Mock(return_value=schemas)
    small = {"context_limit": 8192, "最大输出": 2048}
    large = {"context_limit": 128000}
    reduced = engine.get_session_tools_schema("one", small)
    names = [s["function"]["name"] for s in reduced]
    assert names == ["read", "tool_search", "tool_execute", "calendar", "skill", "websearch"]
    assert "bash" not in reduced[1]["function"]["description"]
    assert count_tools_tokens(reduced) < 2048
    cfg.tool_loading.value = "full"
    assert engine.get_session_tools_schema("one", large) == schemas
    assert engine.get_session_tools_schema("one", small) == reduced
    engine._aggregate_tools.assert_called_once()
    assert engine.get_session_tools_schema("two", small) == schemas


def test_budget_does_not_drop_tools_if_discovery_is_unavailable():
    from plugins.tool_backend.toolkit.tool_loading import fit_tool_budget

    schemas = _schemas("read", "tool_search", "bash")
    assert fit_tool_budget(schemas, {"context_limit": 500}, set()) == schemas


def test_auto_defers_specialists_without_losing_pins_or_team():
    tools = _schemas(
        "read", "grep", "edit", "write", "bash", "show_artifacts", "capture_preview", "tool_search", "tool_execute",
        "programmatic", "multi_edit", "subagent", "team_manage", "team_send_message",
    )
    before = deepcopy(tools)
    cfg = _config(pins=["multi_edit", "absent"])

    def names(schemas, **kwargs):
        return [s["function"]["name"] for s in project_tools(schemas, cfg, **kwargs)]

    direct = [
        "read", "grep", "edit", "write", "bash", "show_artifacts",
        "tool_search", "tool_execute", "programmatic", "multi_edit",
    ]
    assert names(tools) == direct
    assert names(tools + _schemas("team_task")) == direct + ["team_manage", "team_send_message", "team_task"]
    explicit = {"tool_execute", "tool_search", "programmatic"}
    assert names(tools, direct_names=explicit) == ["tool_search", "tool_execute", "programmatic"]
    assert project_tools(tools, _config("full")) == before
    assert project_tools([s for s in tools if s["function"]["name"] != "tool_execute"], cfg) == [
        s for s in before if s["function"]["name"] != "tool_execute"
    ]
    assert tools == before


def test_compact_auto_preserves_pins_direct_modes_and_discovery():
    schemas = _schemas("read", "tool_search", "show_artifacts", "capture_preview", "mcp_manage", "tool_execute")
    cfg = _config(pins=["show_artifacts"])
    assert conversation_tools(schemas, settings=cfg, compact=True) == [*schemas[:3], schemas[-1]]
    assert conversation_tools(schemas, settings=cfg) == [*schemas[:3], *schemas[4:]]
    pinned = _config(pins=["capture_preview"])
    assert conversation_tools(schemas, settings=pinned, compact=True) == [*schemas[:2], schemas[3], schemas[-1]]
    assert conversation_tools(schemas[:-1], settings=cfg, compact=True) == schemas[:-1]
    assert conversation_tools(schemas, settings=_config("full"), compact=True) == schemas
    direct = {s["function"]["name"] for s in schemas}
    assert conversation_tools(schemas, settings=cfg, direct_names=direct, compact=True) == schemas


def test_discovery_honors_revoked_management_even_with_old_registry(monkeypatch):
    from plugins.tool_backend import dependencies
    from plugins.tool_backend.toolkit.registry import ToolRegistry
    from plugins.tool_backend.toolkit.tool_loading import can_discover

    stale = Mock()
    stale.get.return_value = SimpleNamespace(schema=_schemas("manage_capabilities")[0])
    stale.apply_schema_filters.side_effect = lambda schemas, ctx: schemas
    monkeypatch.setattr(ToolRegistry, "get_instance", lambda: stale)
    cfg = dependencies.base_settings()
    item = cfg.ai_capability_management
    original = item.value
    try:
        item.value = False
        assert not can_discover("manage_capabilities", "old", ())
        assert not can_discover("manage_settings", "old", ())
        stale.get.assert_not_called()
    finally:
        item.value = original
