# -*- coding: utf-8 -*-
"""会话级工具 schema 快照（冻结）回归测试

契约：tools 是请求前缀最外层，服务端 prompt cache 按前缀匹配；
会话内必须完全冻结，插件工具增删改、热重载、MCP 启停均不得改动当前会话的
工具定义（新工具由 tool_search 按需查询定义 + tool_execute 中转调用）。
换代条件只有：换会话 / 换 agent / 进出团队。
"""

import copy
import threading


class _FakeAgentMgr:
    """最小 agent_manager：记录聚合次数并返回可控 schema"""

    def __init__(self, tools):
        self.calls = 0
        self.tools = tools

    def get_agent_tools_schema(self, agent_name, **kwargs):
        self.calls += 1
        return copy.deepcopy(self.tools)


def _tool(name: str, desc: str = "d") -> dict:
    return {
        "type": "function",
        "function": {"name": name, "description": desc, "parameters": {"type": "object", "properties": {}}},
    }


def _engine(mgr):
    from plugins.session_backend.core.engines.ui.engine import UIEngine

    engine = UIEngine.__new__(UIEngine)
    engine._agent_manager = mgr
    engine._get_agent_manager = lambda: mgr
    engine._current_agent = "build"
    engine._tool_resources = None
    engine._tools_snapshot = None
    engine._tools_snapshot_lock = threading.Lock()
    return engine


def test_snapshot_reused_within_session():
    """同一会话反复取 → 只聚合一次"""
    mgr = _FakeAgentMgr([_tool("bash")])
    engine = _engine(mgr)

    first = engine.get_session_tools_schema("s1")
    second = engine.get_session_tools_schema("s1")

    assert mgr.calls == 1
    assert first == second


def test_snapshot_survives_hot_reload():
    """模拟插件工具热重载：注册表变了，当前会话快照不变"""
    mgr = _FakeAgentMgr([_tool("bash")])
    engine = _engine(mgr)
    before = engine.get_session_tools_schema("s1")

    # 热重载：工具描述变了 + 新增工具
    mgr.tools = [_tool("bash", "新描述"), _tool("grep")]

    after = engine.get_session_tools_schema("s1")
    assert mgr.calls == 1, "热重载不得触发重新聚合"
    assert after == before, "当前会话工具定义必须冻结"


def test_snapshot_rotates_on_new_session():
    """新会话 → 拿最新注册表内容"""
    mgr = _FakeAgentMgr([_tool("bash")])
    engine = _engine(mgr)
    engine.get_session_tools_schema("s1")

    mgr.tools = [_tool("bash", "新描述"), _tool("grep")]
    tools = engine.get_session_tools_schema("s2")

    assert mgr.calls == 2
    assert [t["function"]["name"] for t in tools] == ["bash", "grep"]


def test_snapshot_rotates_on_agent_switch():
    """切 agent → 换代（不同 agent 工具集不同）"""
    mgr = _FakeAgentMgr([_tool("bash")])
    engine = _engine(mgr)
    engine.get_session_tools_schema("s1")

    engine._current_agent = "explore"
    engine.get_session_tools_schema("s1")

    assert mgr.calls == 2


def test_snapshot_returned_copy_is_isolated():
    """返回值是深拷贝：调用方改写不污染快照"""
    mgr = _FakeAgentMgr([_tool("bash")])
    engine = _engine(mgr)

    tools = engine.get_session_tools_schema("s1")
    tools[0]["function"]["description"] = "被污染"

    assert engine.get_session_tools_schema("s1")[0]["function"]["description"] != "被污染"


def test_plugin_tool_changes_never_rotate_snapshot(monkeypatch):
    """插件工具增删改一律不换代：tools 前缀永远稳定

    新工具由 tool_search 按需查询定义 + tool_execute 中转调用；
    移除工具调用时由 ToolResources 返 Unknown tool。
    """
    from plugins.session_backend.core.conversation.backend import ChatBackend
    from plugins.hook_dispatch.core.hooks import hook_manager

    mgr = _FakeAgentMgr([_tool("bash")])
    engine = _engine(mgr)
    backend = type("B", (), {"chat_engine": engine})()
    monkeypatch.setattr(ChatBackend, "_active_instances", {backend}, raising=False)

    engine.get_session_tools_schema("s1")

    # 模拟完整一轮插件工具变更：UI 组件、工具新增/变更/移除、MCP 启停
    hook_manager.trigger_plugin_changed_hook({"action": "updated", "diff": {"ui": True}})
    hook_manager.trigger_plugin_changed_hook({"action": "installed", "diff": {"tools_added": ["grep"]}})
    hook_manager.trigger_plugin_changed_hook({"action": "updated", "diff": {"tools_updated": ["bash"]}})
    hook_manager.trigger_plugin_changed_hook({"action": "uninstalled", "diff": {"tools_removed": ["grep"]}})
    hook_manager.trigger_plugin_changed_hook({"action": "mcp_connected", "diff": {"mcp_added": ["github"]}})

    after = engine.get_session_tools_schema("s1")
    assert mgr.calls == 1, "插件工具增删改不得触发快照换代"
    assert after == [_tool("bash")], "当前会话工具定义必须冻结"


def test_presend_worker_uses_tools_provider():
    """发送路径：InputPreparation 优先走注入的快照提供方，跳过自身聚合"""
    from unittest.mock import MagicMock

    from plugins.session_backend.core.engines.ui.engine import InputPreparation

    session = MagicMock(session_id="s1")
    calls = []
    worker = InputPreparation(
        hook_mgr=None, session=session, user_text="hi", content_to_store="hi",
        user_prompt_ctx=None, pre_user_ctx=None, post_user_ctx=None, llm_config={},
        adapter=MagicMock(), current_agent="build", window_workdir=".", agent_manager=MagicMock(),
        tool_resources=MagicMock(), tools_provider=lambda sid: calls.append(sid) or [{"sentinel": True}],
    )
    worker.run()

    assert calls == ["s1"]
    assert worker._available_tools == [{"sentinel": True}]
    worker._agent_manager.get_agent_tools_schema.assert_not_called()


def test_restart_restores_order_but_never_restores_a_stale_tool():
    import json
    from types import SimpleNamespace
    from plugins.session_backend.core.conversation.chat_session import ChatSession

    def request(session, tools, agent="build"):
        engine = _engine(_FakeAgentMgr(tools))
        engine._current_agent = agent
        engine._session_manager = SimpleNamespace(get_current_session=lambda: session)
        return engine.get_session_tools_schema(session.session_id)

    session = ChatSession()
    initial = [_tool("bash", "private description"), _tool("read")]
    assert request(session, initial) == initial
    blob = json.dumps(session.to_dict())
    assert "private description" not in blob
    resumed = ChatSession.from_dict(json.loads(blob))
    assert request(resumed, initial[::-1]) == initial
    updated = [_tool("read"), _tool("bash", "changed")]
    assert request(resumed, updated) == updated[::-1]
    assert request(resumed, updated, agent="review") == updated
    assert request(resumed, [_tool("read")]) == [_tool("read")]
    resumed.metadata["prompt_tool_order_v1"] = {"scope": [], "order": [None]}
    assert request(resumed, updated) == updated


def test_budget_projection_reuses_only_same_frozen_catalog_and_effective_limit(monkeypatch):
    from plugins.tool_backend.toolkit import tool_loading

    tools = [_tool("tool_search"), _tool("tool_execute"), _tool("read"), _tool("bash", "word " * 4000)]
    engine = _engine(_FakeAgentMgr(tools))
    snapshots = {sid: dict(tools=copy.deepcopy(tools), pins=set(), hash=sid) for sid in ("a", "b")}
    monkeypatch.setattr(engine, "_get_tools_snapshot", snapshots.__getitem__)
    fits = []
    fit = tool_loading._fit_tools

    def track(items, pins, model, budget):
        fits.append((model, budget))
        return fit(items, pins, model, budget)

    monkeypatch.setattr(tool_loading, "_fit_tools", track)
    small = dict(context_limit=4096, model="gpt-4")
    original = engine.get_session_tools_schema("a", small)
    assert len(original) == 3
    original[0]["function"]["parameters"]["properties"]["bad"] = {}
    again = engine.get_session_tools_schema("a", dict(small, temperature=0.5))
    assert not again[0]["function"]["parameters"]["properties"] and len(fits) == 1
    assert engine.get_session_tools_schema("b", small) == again and len(fits) == 2
    assert engine.get_session_tools_schema("a", small) == again and len(fits) == 2
    engine.get_session_tools_schema("a", dict(small, model="gpt-4o"))
    assert len(fits) == 3
    assert engine.get_session_tools_schema("a", dict(context_limit=128000, model="gpt-4o")) == tools
    assert len(fits) == 4 and fits[-1][1] > fits[-2][1]
    snapshots["b"]["pins"].add("bash")
    assert len(engine.get_session_tools_schema("b", small)) == 4 and len(fits) == 5


def test_only_new_auto_sessions_start_with_compact_tool_prefix(monkeypatch):
    from types import SimpleNamespace

    from plugins.session_backend import dependencies
    from plugins.session_backend.core.conversation.chat_session import ChatSession

    cfg = SimpleNamespace(
        tool_loading=SimpleNamespace(value="auto"),
        mcp_enabled=SimpleNamespace(value=True),
        pinned_tools=SimpleNamespace(value=[]),
    )
    monkeypatch.setattr(dependencies, "base_settings", lambda: cfg)
    catalog = [_tool(name) for name in ("tool_search", "show_artifacts", "read", "tool_execute")]

    def request(session, tools):
        engine = _engine(_FakeAgentMgr(tools))
        engine._session_manager = SimpleNamespace(get_current_session=lambda: session)
        return engine.get_session_tools_schema(session.session_id)

    history = [{"role": "user", "content": "first"}, {"role": "assistant", "content": "ok"}]
    old = ChatSession(messages=history)
    assert request(old, catalog) == catalog
    fresh = ChatSession(messages=history[:1])
    first = request(fresh, catalog)
    assert first == [catalog[0], *catalog[2:]]
    fresh.messages = history
    resumed = ChatSession.from_dict(fresh.to_dict())
    assert request(resumed, catalog[::-1]) == first


def test_management_user_opt_in_rotates_only_its_authorization_snapshot(monkeypatch):
    from plugins.session_backend import dependencies

    cfg = dependencies.base_settings()
    item = cfg.ai_capability_management
    registry = dependencies.tools_registry()
    enabled = set()
    monkeypatch.setattr(registry, "has", lambda name: name in enabled)
    original = item.value
    try:
        item.value = False
        mgr = _FakeAgentMgr([_tool("bash")])
        engine = _engine(mgr)
        assert engine.get_session_tools_schema("s1") == [_tool("bash")]
        item.value = True
        engine.get_session_tools_schema("s1")
        assert mgr.calls == 2
        enabled.update(("manage_capabilities", "manage_settings"))
        mgr.tools = [_tool("bash"), _tool("manage_capabilities"), _tool("manage_settings")]
        assert "manage_capabilities" in engine._get_tools_snapshot("s1")["available_names"]
        assert mgr.calls == 3
        item.value = False
        assert "manage_capabilities" not in engine._get_tools_snapshot("s1")["available_names"]
        assert mgr.calls == 4
    finally:
        item.value = original


def test_explicit_refresh_removes_only_selected_frozen_catalog():
    mgr = _FakeAgentMgr([_tool("bash"), _tool("qa_fixture")])
    engine = _engine(mgr)
    assert engine.get_session_tools_schema("s1") == mgr.tools
    assert engine.get_session_tools_schema("s2") == mgr.tools
    mgr.tools = [_tool("bash")]
    assert "qa_fixture" in engine._get_tools_snapshot("s1")["available_names"]
    engine.invalidate_tools_snapshot("s1")
    assert "qa_fixture" not in engine._get_tools_snapshot("s1")["available_names"]
    assert "qa_fixture" in engine._get_tools_snapshot("s2")["available_names"]
