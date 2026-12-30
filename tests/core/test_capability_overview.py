"""按需会话只投影可用定义，不提前披露目录或改动系统提示。"""

import json
from types import SimpleNamespace

import pytest

from plugins.tool_runtime.toolkit.registry import ToolRegistry
from plugins.tool_runtime.toolkit.tool_loading import conversation_tools
from tests.core.test_schema_role_prune import _agent_manager, _register, fresh_state as fresh_state
from tests.core.test_tool_loading import _config, _schemas
from tests.core.test_tools_schema_snapshot import _engine, _FakeAgentMgr


def _description(tools):
    return next(t["function"]["description"] for t in tools if t["function"]["name"] == "tool_search")


@pytest.mark.parametrize("mode", ["coding", "search", "full"])
def test_profile_never_preloads_catalog(monkeypatch, mode):
    from plugins.assistant_hub.tools import schema_filter

    cfg = _config("auto" if mode == "full" else "full")
    monkeypatch.setattr("plugins.foundation.utils.config.Settings.get_instance", lambda: cfg)
    monkeypatch.setattr("plugins.tool_runtime.toolkit._ensure_plugin_tools_loaded", lambda: None)
    monkeypatch.setattr(schema_filter, "_get_manager", lambda: SimpleNamespace(tool_access_for=lambda sid: mode))
    reg = ToolRegistry.get_instance()
    reg.register_schema_filter("test", schema_filter.filter_tools_schema)
    for name in ("tool_search", "tool_execute", "mcp_manage", "read", "optical", "hidden", "crew"):
        _register(name, team_only=name == "crew")
    for name, group in (("optical", "星图校准"), ("hidden", "保密记录"), ("crew", "成员工具")):
        entry = reg.get(name)
        assert entry is not None
        entry.group = group
    agent = SimpleNamespace(permission={"hidden": "deny", "mcp": "deny"}, tools={})
    mcp = SimpleNamespace(get_tool_schemas=lambda: _schemas("mcp__secret__fetch"))
    manager = _agent_manager({"build": agent}, SimpleNamespace(mcp_manager=mcp, _team_window_id=""))
    engine = _engine(manager)
    snap = engine._get_tools_snapshot("first")
    desc = _description(snap["tools"])
    assert "按需能力概览" not in desc and "星图校准" not in desc
    assert not any(term in desc for term in ("保密记录", "成员工具", "secret"))
    assert ("read" in [s["function"]["name"] for s in snap["tools"]]) == (mode != "search")


def test_snapshot_frozen_across_hot_reload_and_mode_change(monkeypatch):
    cfg = _config()
    monkeypatch.setattr("plugins.foundation.utils.config.Settings.get_instance", lambda: cfg)
    mgr = _FakeAgentMgr(_schemas("tool_search", "tool_execute", "probe"))
    mgr.tools[-1]["function"]["description"] = "光谱校准"
    engine = _engine(mgr)

    def wire(sid):
        snap = engine._model_tools_snapshot(sid, {"context_limit": 8192})
        return json.dumps(snap["tools"], ensure_ascii=False)

    first = wire("A")
    assert "光谱校准" not in first
    mgr.tools[-1]["function"]["description"] = "潮位预测"
    assert first == wire("A")
    assert first == wire("B")
    cfg.tool_loading.value = "full"
    assert first == wire("A")
    assert "潮位预测" in wire("C")
    assert mgr.calls == 3


def test_ui_and_send_use_identical_unchanged_prompt():
    from plugins.conversation_engine.core.context.builder import ContextBudgetAllocator
    from plugins.conversation_engine.core.conversation.chat_session import ChatSession
    from plugins.foundation.infra.token_estimator import per_message_tokens
    from tests.core.test_engine_snapshot_optimization import _make_engine_with_session

    session = ChatSession()
    session.system_prompt = "基础规则"
    session._system_prompt_workdir = ""
    engine = _make_engine_with_session([], system_prompt=session.system_prompt)
    assert engine._tools_snapshot is not None
    engine._tools_snapshot.update(tools=_schemas("tool_search", "tool_execute"), pins=set(), hash="guided")
    builder = ContextBudgetAllocator(None)
    for _ in range(2):
        prompt = builder.build_messages(session, engine._get_model_config())[0]
        assert prompt["content"] == "基础规则"
        assert session.system_prompt == "基础规则"
        snap = engine.get_context_usage_snapshot()
        breakdown = snap["breakdown"]
        assert isinstance(breakdown, list)
        costs = {b["key"]: b["tokens"] for b in breakdown}
        assert costs["system"] == per_message_tokens(prompt, "gpt-4")
        assert costs["tools"] > 0


def test_dynamic_mcp_denial_does_not_depend_on_registered_servers():
    from plugins.conversation_engine.core.conversation.agent import resolve_denied_tools

    manager = _agent_manager({"build": SimpleNamespace(permission={}, tools={})})
    name = "mcp__test__only"
    assert not resolve_denied_tools(manager, "build")
    assert name in resolve_denied_tools(manager, "build", {name: "deny"})
    assert "mcp" in resolve_denied_tools(manager, "build", {"mcp": "deny"})
    assert not resolve_denied_tools(manager, "build")


def test_private_index_terms_and_stale_mcp_are_not_advertised():
    _register("probe")
    reg = ToolRegistry.get_instance()
    entry = reg.get("probe")
    assert entry is not None
    entry.metadata["discovery_terms"] = ["检索专用"]
    cfg = _config()
    cfg.mcp_enabled.value = False
    tools = conversation_tools(_schemas("tool_search", "tool_execute", "probe", "mcp__stale__op"), settings=cfg)
    assert "检索专用" not in str(tools) and "stale" not in str(tools)


def test_registry_reads_only_from_active_version(monkeypatch):
    from dataclasses import replace

    from drifox_zero import turns

    registry = ToolRegistry()
    monkeypatch.setattr(ToolRegistry, "_instance", registry)
    for name in ("probe", "hidden"):
        assert registry.register(name, {}, source="plugin:demo", danger="safe", group=f"old {name}")
    before = registry.snapshot()
    session = turns.Version()
    updated = {name: replace(entry, group=f"new {name}") for name, entry in before.items()}
    registry.replace_plugin_tools("demo", before, updated, None)
    names = ["probe", "missing", "probe"]
    assert session.run(registry.get_many, names) == [before["probe"], None, before["probe"]]
    assert registry.get_many(names) == [updated["probe"], None, updated["probe"]]
    registry.unregister_by_source("plugin:demo")
    assert session.run(registry.get_many, names) == [None] * 3
