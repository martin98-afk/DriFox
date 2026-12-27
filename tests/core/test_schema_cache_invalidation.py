# -*- coding: utf-8 -*-
"""
Schema 缓存失效 / 深拷贝隔离 / team_only 过滤测试

覆盖（T2 计划 P6 + P7 + T14 补充 2）：
P6 — 缓存失效：
- 注册新工具 → get_builtin_tools_schema 立即含（registry version 变化驱动缓存失效）
- 缓存命中（无变化）→ 内容一致
补充 2 — 深拷贝隔离：
- 未命中路径返回深拷贝：改返回值 description 后二次调用不变（不污染 registry 与缓存）
P7 — team_only 过滤：
- 注册 team_only 工具 → AgentManager.get_agent_tools_schema 非团队场景过滤（LLM 看不到）
- registry.team_only_tools() 正确列出

运行: python -m pytest tests/core/test_schema_cache_invalidation.py -v
"""
import os
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import plugins.tool_runtime.toolkit as tools_mod
from plugins.tool_runtime.toolkit import compact_tool_schemas, get_builtin_tools_schema
from plugins.tool_runtime.toolkit.registry import ToolRegistry


@pytest.fixture(autouse=True)
def fresh_state(monkeypatch):
    """用例自己注册测试工具，退出后恢复原有工具表和对应的缓存。"""
    monkeypatch.setattr(ToolRegistry, "_instance", ToolRegistry())
    monkeypatch.setattr(tools_mod, "_plugin_tools_loaded", True)
    monkeypatch.setattr(tools_mod, "_CACHE_RESULT", None)
    monkeypatch.setattr(tools_mod, "_CACHE_VERSION", -1)
    monkeypatch.setattr(tools_mod, "_CACHE_TIMESTAMP", 0.0)
    monkeypatch.setattr(tools_mod, "_CACHE_AGENT_REF", None)
    monkeypatch.setattr(tools_mod, "_CACHE_REGISTRY_REF", None)


def _register(name, danger="safe", team_only=False, **meta):
    schema = {
        "type": "function",
        "function": {"name": name, "description": f"{name} desc",
                     "parameters": {"type": "object", "properties": {}}},
    }
    return ToolRegistry.get_instance().register(
        name, schema, impl=lambda **kw: "ok", danger=danger,
        source="plugin:test", team_only=team_only, **meta,
    )


def _schema_names(schemas):
    return {s["function"]["name"] for s in schemas}


def test_compact_schema_prioritizes_existing_batch_paths():
    def schema(name):
        return {"type": "function", "function": {"name": name}}

    ordered = compact_tool_schemas([schema("bash"), schema("read"), schema("programmatic"), schema("custom")])
    assert [item["function"]["name"] for item in ordered] == ["programmatic", "read", "bash", "custom"]


def test_single_projection_uses_live_entry_without_full_scan(monkeypatch):
    reg = ToolRegistry.get_instance()
    _register("old", metadata={"superseded_by": "new"})
    _register("new")
    _register("send_parent")
    old, new, parent = (reg.get(name).schema for name in ("old", "new", "send_parent"))
    assert compact_tool_schemas([old, new]) == [new]
    monkeypatch.setattr(reg, "list", lambda: pytest.fail("单工具不应扫描注册表"))
    assert compact_tool_schemas([parent]) == []
    assert compact_tool_schemas([parent], is_subagent_call=True) == [parent]
    assert compact_tool_schemas([old]) == [old]
    reg.unregister("old")
    _register("old", metadata={"superseded_by": "old"})
    assert compact_tool_schemas([old]) == []


def test_subset_projection_does_not_scan_hidden_tools_or_defer_to_absent_replacements(monkeypatch):
    reg = ToolRegistry.get_instance()
    _register("legacy", metadata={"superseded_by": "modern"})
    for name in ("modern", "read", "other", "hidden"):
        _register(name)
    old, new, read, other = (reg.get(name).schema for name in ("legacy", "modern", "read", "other"))
    monkeypatch.setattr(reg, "list", lambda: pytest.fail("局部投影不应扫描注册表"))
    assert compact_tool_schemas([old, other, read]) == [read, old, other]
    assert compact_tool_schemas([old, other, new, read]) == [read, other, new]
    reg.unregister("legacy")
    _register("legacy")
    assert compact_tool_schemas([old, new]) == [old, new]


class TestSchemaCacheInvalidation:
    """P6：缓存失效"""

    def test_new_tool_appears_immediately(self):
        """注册新工具 → schema 立即含（version 比对失效缓存）"""
        _register("cache_tool_a")
        first = get_builtin_tools_schema()
        assert "cache_tool_a" in _schema_names(first)

        # 再注册一个 → 缓存失效 → 新工具立即可见
        _register("cache_tool_b")
        second = get_builtin_tools_schema()
        assert "cache_tool_b" in _schema_names(second)

    def test_unregister_invalidates_cache(self):
        """注销工具 → schema 不再含（缓存同步失效）"""
        _register("cache_tool_del")
        assert "cache_tool_del" in _schema_names(get_builtin_tools_schema())

        reg = ToolRegistry.get_instance()
        reg.unregister("cache_tool_del")
        names = _schema_names(get_builtin_tools_schema())
        assert "cache_tool_del" not in names

    def test_cache_hit_consistent(self):
        """无变化时二次调用内容一致（缓存命中）"""
        _register("cache_tool_stable")
        s1 = get_builtin_tools_schema()
        s2 = get_builtin_tools_schema()
        assert s1 == s2


class TestDeepCopyIsolation:
    """补充 2：返回副本修改不污染 registry"""

    def test_modify_returned_desc_does_not_pollute(self):
        """改返回值 description → 二次调用不变（深拷贝隔离）"""
        _register("cache_copy_tool")
        s1 = get_builtin_tools_schema()
        target = next(s for s in s1 if s["function"]["name"] == "cache_copy_tool")
        target["function"]["description"] = "被污染的描述"

        # 二次调用：description 仍为原始值（缓存/registry 未被污染）
        s2 = get_builtin_tools_schema()
        target2 = next(s for s in s2 if s["function"]["name"] == "cache_copy_tool")
        assert target2["function"]["description"] == "cache_copy_tool desc"

    def test_modify_returned_schema_structure_isolated(self):
        """改返回值参数结构 → registry 原 schema 不受影响"""
        _register("cache_copy_struct")
        s1 = get_builtin_tools_schema()
        for s in s1:
            if s["function"]["name"] == "cache_copy_struct":
                s["function"]["parameters"]["properties"]["hacked"] = {"type": "string"}

        reg_schema = ToolRegistry.get_instance().get("cache_copy_struct").schema
        assert "hacked" not in reg_schema["function"]["parameters"]["properties"]


class TestTeamOnlyFilter:
    """P7：team_only 工具从非团队 schema 过滤"""

    def _make_agent_manager(self, monkeypatch):
        """构造最小 AgentManager（__new__ 绕过）+ 注入 fake agent"""
        from plugins.conversation_engine.core.conversation.agent import AgentManager

        am = AgentManager.__new__(AgentManager)
        am._agents = {}
        am._hidden_agents = {}
        am._builtin_tools = None  # 非团队场景：无窗口团队上下文
        fake_agent = object()
        monkeypatch.setattr(am, "get_agent", lambda name: fake_agent)
        return am

    def test_team_only_filtered_for_non_team(self, monkeypatch):
        """非团队场景：team_only 工具从 schema 过滤（LLM 看不到）"""
        _register("team_tool_x", team_only=True)
        _register("normal_tool_y")

        am = self._make_agent_manager(monkeypatch)
        schemas = am.get_agent_tools_schema("any-agent", builtin_tools=None)
        names = _schema_names(schemas)
        assert "normal_tool_y" in names
        assert "team_tool_x" not in names, "非团队成员不应看到 team_only 工具"

    def test_team_only_tools_listed_in_registry(self):
        """registry.team_only_tools() 正确列出 team_only 工具"""
        _register("team_only_a", team_only=True)
        _register("team_only_b", team_only=True)
        _register("not_team_c")
        tools = ToolRegistry.get_instance().team_only_tools()
        assert "team_only_a" in tools
        assert "team_only_b" in tools
        assert "not_team_c" not in tools


class TestAgentDimensionIsolation:
    """D2b：get_builtin_tools_schema 按 agent_manager 实例隔离缓存。

    subagent 描述已固定（不拼动态名单，避免清单增删改 tools 前缀），
    但缓存仍必须按 agent 实例隔离（多窗口 agent 可不同）。本用例验证：
    A/B 交替调用各自稳定，且同一 agent 重复调用 description 逐字相等
    （命中自己的缓存，不串到对方）。revert（去掉 agent ref 比对）→
    B 会命中 A 缓存；若将来有人重新引入动态名单，本用例的相等断言仍会兜住。
    """

    class _FakeAgentManager:
        def __init__(self, names):
            self._names = names

        def list_subagent_names(self, include_hidden=True):
            return self._names

    @pytest.fixture(autouse=True)
    def _load_system_plugins(self):
        """此组用例显式加载系统工具以取得真实的 subagent 描述"""
        from plugins.tool_runtime.loaders.plugin_tool_loader import load_plugin_tools

        load_plugin_tools()
        yield

    @staticmethod
    def _subagent_desc(schemas):
        for s in schemas:
            if s["function"]["name"] == "subagent":
                return s["function"]["description"]
        return None

    def test_agent_dimension_isolated(self):
        """A（有子智能体）与 B（无）交替调用 → 各自稳定，且缓存按 agent 归属重建"""
        import plugins.tool_runtime.toolkit as at

        am_a = self._FakeAgentManager(["agent-alpha"])
        am_b = self._FakeAgentManager([])  # 无子智能体

        s_a1 = get_builtin_tools_schema(am_a)
        desc_a1 = self._subagent_desc(s_a1)
        assert at._CACHE_AGENT_REF is am_a, "首次调用应重建缓存并绑定 A"
        s_b = get_builtin_tools_schema(am_b)  # revert 后这里会命中 A 缓存（缺陷）
        desc_b = self._subagent_desc(s_b)
        assert at._CACHE_AGENT_REF is am_b, "切到 B 必须重建，不得命中 A 的缓存"
        s_a2 = get_builtin_tools_schema(am_a)
        desc_a2 = self._subagent_desc(s_a2)
        assert at._CACHE_AGENT_REF is am_a, "切回 A 必须重建，不得复用 B 的缓存"

        assert desc_a1 and desc_b and desc_a2
        # 预设查询指引在 agent 参数内。检查两种缓存投影，避免改写工具总描述。
        for schemas in (s_a1, s_b, s_a2):
            launch = next(s["function"] for s in schemas if s["function"]["name"] == "subagent")
            assert "subagent_list" in launch["parameters"]["properties"]["agent"]["description"]
        assert desc_b == desc_a1
        # 同一 agent 两次调用必须逐字相等（描述稳定）
        assert desc_a1 == desc_a2, "切回 A 应拿到同一份描述"
