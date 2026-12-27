# -*- coding: utf-8 -*-
"""P1-2 schema 按角色裁剪：resolve_denied_tools + team_only 顺序 + tool_search 三路径 + 空 tools。

硬约束对应：
- 不新增快照字段（会话级冻结见 engine._get_tools_snapshot）
- team_only 判定先于 denied（白名单语义下 team_manage 会被 resolve 成 deny）
- _DENIED_CACHE key 禁用 id()，用内容指纹 + registry version
- tool_search 搜索 / 名录 / 精确三路径同口径过滤
- 空 tools 不进请求 payload（transport 均有 if tools 守卫）
"""

import importlib.util
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import orjson
import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import plugins.tool_runtime.toolkit as tools_mod
from plugins.tool_runtime.toolkit.registry import ToolRegistry


@pytest.fixture(autouse=True)
def fresh_state(isolated_tools):
    from plugins.conversation_engine.core.conversation.agent import _DENIED_CACHE

    tools_mod._CACHE_RESULT = None
    tools_mod._CACHE_VERSION = -1
    tools_mod._CACHE_TIMESTAMP = 0.0
    tools_mod._CACHE_AGENT_REF = None
    _DENIED_CACHE.clear()
    yield
    tools_mod._CACHE_RESULT = None
    tools_mod._CACHE_AGENT_REF = None
    _DENIED_CACHE.clear()


def _register(name, team_only=False):
    schema = {
        "type": "function",
        "function": {
            "name": name,
            "description": f"{name} desc",
            "parameters": {"type": "object", "properties": {}},
        },
    }
    # aliases 必须给：ToolNameMapper.is_known 只认别名表里的工具，
    # 无别名的注册会让权限白名单被过滤成空（denied 恒空、用例假绿）。
    return ToolRegistry.get_instance().register(
        name, schema, impl=lambda **kw: "ok", danger="safe",
        source="plugin:test", team_only=team_only, aliases=[name.capitalize()],
    )


def _names(schemas):
    return {s["function"]["name"] for s in schemas}


def _agent_manager(agents=None, builtin_tools=None):
    from plugins.conversation_engine.core.conversation.agent import AgentManager

    am = AgentManager.__new__(AgentManager)
    am._agents = dict(agents or {})
    am._hidden_agents = {}
    am._builtin_tools = builtin_tools
    return am


def _load_tool_search():
    path = PROJECT_ROOT / "plugins" / "assistant_hub" / "tools" / "tool_search_tools.py"
    spec = importlib.util.spec_from_file_location("_tool_search_prune_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_openai_chat():
    path = PROJECT_ROOT / "plugins" / "system-transports" / "transports" / "openai_chat.py"
    spec = importlib.util.spec_from_file_location("_openai_chat_prune_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------- 1) fake agent 兜底 ----------


def test_fake_agent_object_keeps_full_schema(monkeypatch):
    _register("prune_a")
    _register("prune_b")
    am = _agent_manager()
    monkeypatch.setattr(am, "get_agent", lambda name: object())

    names = _names(am.get_agent_tools_schema("x", builtin_tools=None))
    assert {"prune_a", "prune_b"} <= names


# ---------- 2) team_only 不被白名单误裁 ----------


def test_team_only_tool_not_pruned_by_whitelist(monkeypatch):
    _register("team_manage", team_only=True)
    _register("read")
    _register("write")

    class _Agent:
        permission = {}
        tools = {"read": True}  # 白名单语义：team_manage 会被 resolve 成 deny

    am = _agent_manager({"a": _Agent()})
    bt = SimpleNamespace(_team_window_id="w1")

    class _TM:
        @staticmethod
        def is_team_member(window_id):
            return True

    monkeypatch.setattr(
        "plugins.tool_runtime.team.team_manager.TeamManager.get_instance", staticmethod(lambda: _TM())
    )

    names = _names(am.get_agent_tools_schema("a", builtin_tools=bt))
    assert "team_manage" in names, "team_only 分支必须先于 denied，否则团队工具被误裁"
    assert "read" in names
    assert "write" not in names


# ---------- 3) tool_search 三条路径不返回 denied ----------


def test_tool_search_three_paths_skip_denied(monkeypatch):
    ts = _load_tool_search()
    _register("read")
    _register("write")
    regs = ToolRegistry.get_instance().list()
    monkeypatch.setattr(ts, "_tool_api", lambda kind="read": {"list": lambda: regs})

    ctx = {"denied_tools": frozenset({"write"})}

    keyword = ts._search_impl(dict(ctx), queries=["write"])
    assert "## write" not in keyword.content

    listing = ts._search_impl(dict(ctx), mode="list")
    assert "write" not in listing.content and "read" in listing.content

    exact = ts._search_impl(dict(ctx), tool_names=["write"])
    assert "## write" not in exact.content


def test_tool_search_mcp_denied_covers_all_mcp(monkeypatch):
    ts = _load_tool_search()

    class _MCP:
        @staticmethod
        def get_tool_schemas(include_ephemeral=False):
            return [{"function": {"name": "mcp__srv__do", "description": "mcp do", "parameters": {}}}]

    ctx = {"denied_tools": frozenset({"mcp"}), "services": {"mcp": _MCP()}}
    listing = ts._search_impl(dict(ctx), mode="list")
    assert "mcp__srv__do" not in listing.content

    keyword = ts._search_impl(dict(ctx), queries=["mcp do"])
    assert "mcp__srv__do" not in keyword.content


# ---------- 4) 缓存稳定 + 切 agent 变一次 ----------


def test_denied_stable_across_calls_and_agent_switch():
    _register("read")
    _register("write")
    _register("bash")

    class _A:
        permission = {"bash": "deny"}
        tools = {}

    class _B:
        permission = {"write": "deny"}
        tools = {}

    am = _agent_manager({"a": _A(), "b": _B()})
    s_a1 = orjson.dumps(am.get_agent_tools_schema("a", builtin_tools=None))
    s_a2 = orjson.dumps(am.get_agent_tools_schema("a", builtin_tools=None))
    s_b = orjson.dumps(am.get_agent_tools_schema("b", builtin_tools=None))
    s_a3 = orjson.dumps(am.get_agent_tools_schema("a", builtin_tools=None))

    assert s_a1 == s_a2 == s_a3, "同 agent 输出必须确定"
    assert s_b != s_a1, "切 agent 必须重新裁剪"


# ---------- 5) 真实 frontmatter：大写白名单归一后只剩 5 ----------


def test_real_frontmatter_uppercase_whitelist(tmp_path):
    md = tmp_path / "caveman.md"
    md.write_text(
        "---\n"
        "name: caveman\n"
        "description: 测试用真实 frontmatter\n"
        "tools:\n"
        "  - Read\n"
        "  - Edit\n"
        "  - Write\n"
        "  - Grep\n"
        "  - Glob\n"
        "---\n"
        "正文\n",
        encoding="utf-8",
    )
    for n in ("read", "edit", "write", "grep", "glob", "bash", "list"):
        _register(n)

    am = _agent_manager()
    agent = am._parse_markdown_agent(md)
    assert agent is not None
    am._agents["caveman"] = agent

    names = _names(am.get_agent_tools_schema("caveman", builtin_tools=None))
    assert names == {"read", "edit", "write", "grep", "glob"}
    assert "bash" not in names


# ---------- 6) 空 tools：schema == [] ----------


def test_empty_tools_schema():
    _register("read")
    _register("write")

    class _Zero:
        permission = {"*": "deny"}
        tools = {}

    am = _agent_manager({"z": _Zero()})
    assert am.get_agent_tools_schema("z", builtin_tools=None) == []


# ---------- 7) 空 tools 不进请求 payload ----------


def test_empty_tools_absent_from_payload():
    mod = _load_openai_chat()
    transport = mod.OpenAIChatTransport()
    captured = {}

    class _Completions:
        @staticmethod
        def create(**kwargs):
            captured.update(kwargs)
            return iter(())

    client = SimpleNamespace(chat=SimpleNamespace(completions=_Completions()))

    transport.create_stream({"模型名称": "gpt-4o"}, [{"role": "user", "content": "x"}], tools=[], client=client)
    assert "tools" not in captured

    # 对照组：非空 tools 必须进 payload（证明捕获机制本身有效）
    tools = [{"type": "function", "function": {"name": "read", "parameters": {}}}]
    transport.create_stream({"模型名称": "gpt-4o"}, [{"role": "user", "content": "x"}], tools=tools, client=client)
    assert captured.get("tools") == tools
