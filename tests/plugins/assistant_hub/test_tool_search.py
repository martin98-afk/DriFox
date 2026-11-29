# -*- coding: utf-8 -*-
"""test_tool_search.py — tool_search 工具（schema 懒加载）单测。"""

import importlib.util
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
_MODULE = _ROOT / "plugins" / "assistant_hub" / "tools" / "tool_search_tools.py"

spec = importlib.util.spec_from_file_location("test_assistant_tool_search_mod", str(_MODULE))
m = importlib.util.module_from_spec(spec)
sys.modules.setdefault("test_assistant_tool_search_mod", m)
spec.loader.exec_module(m)


class _FakeMcp:
    def __init__(self, schemas):
        self._schemas = schemas
        self.calls = []

    def get_tool_schemas(self, include_ephemeral=False):
        self.calls.append(include_ephemeral)
        return self._schemas


def _schema(name: str, desc: str = "", params: dict | None = None) -> dict:
    fn = {"name": name, "description": desc}
    if params is not None:
        fn["parameters"] = params
    return {"type": "function", "function": fn}


def _setup_registry(monkeypatch, tools):
    """tools: [(name, cn, group, desc, aliases)] → 假 registry。"""

    class _R:
        def __init__(self, row):
            self.name, self.cn_name, self.group, self.description, self.aliases = row
            self.schema = _schema(self.name, self.description, {"type": "object", "properties": {}})

    class _Reg:
        def list(self):
            return [_R(t) for t in tools]

        def has(self, name):
            return any(t[0] == name for t in tools)

        def get(self, name):
            return next(_R(t) for t in tools if t[0] == name)

    monkeypatch.setattr(m, "ToolRegistry", type("TR", (), {"get_instance": staticmethod(lambda: _Reg())}))


_TOOLS = [
    ("write", "写入文件", "文件写入", "写文件或覆盖内容", ["写文件"]),
    ("websearch", "网络搜索", "网络", "联网搜索资料", []),
    ("bash", "终端命令", "终端与后台", "执行 shell 命令", []),
    ("read", "读文件", "文件读取", "读取文件内容", []),
]


def test_lookup_by_exact_name(monkeypatch):
    _setup_registry(monkeypatch, _TOOLS)
    out = m._search_impl(tool_ctx={"services": {}}, tool_names=["write"])
    assert out.success and "## write" in out.content and "Parameters:" in out.content


def test_lookup_by_alias(monkeypatch):
    _setup_registry(monkeypatch, _TOOLS)
    out = m._search_impl(tool_ctx={"services": {}}, tool_names=["写文件"])
    assert "## write" in out.content


def test_lookup_not_found(monkeypatch):
    _setup_registry(monkeypatch, _TOOLS)
    out = m._search_impl(tool_ctx={"services": {}}, tool_names=["nonexistent_tool"])
    assert "没有找到" in out.content


def test_query_search_ranking(monkeypatch):
    _setup_registry(monkeypatch, _TOOLS)
    out = m._search_impl(tool_ctx={"services": {}}, queries=["文件"], top_k=2)
    assert "## write" in out.content and "## read" in out.content
    assert "## websearch" not in out.content  # top_k=2 截断


def test_query_bilingual(monkeypatch):
    """双语两组词：任一命中即返回（CodeBuddy 同款建议用法）。"""
    _setup_registry(monkeypatch, _TOOLS)
    out = m._search_impl(tool_ctx={"services": {}}, queries=["文件", "file"])
    assert "## write" in out.content or "## read" in out.content


def test_query_multiword_and(monkeypatch):
    """单 query 内空格分词 AND："web search" 同时命中 name 才计分。"""
    _setup_registry(monkeypatch, _TOOLS)
    out = m._search_impl(tool_ctx={"services": {}}, queries=["web search"])
    assert "## websearch" in out.content


def test_mcp_tools_searchable(monkeypatch):
    _setup_registry(monkeypatch, _TOOLS)
    mcp = _FakeMcp([_schema("mcp__time__current_time", "获取当前时间", {"type": "object"})])
    out = m._search_impl(tool_ctx={"services": {"mcp": mcp}}, queries=["时间", "time"])
    assert "## mcp__time__current_time" in out.content
    # 搜索面必须请求含临时开启的 schema：否则上下文压缩后模型
    # 找不回临时开启服务器的工具定义，等于白开
    assert mcp.calls and mcp.calls[0] is True


def test_self_excluded(monkeypatch):
    _setup_registry(monkeypatch, _TOOLS + [("tool_search", "搜索工具", "工具搜索", "搜索工具", [])])
    out = m._search_impl(tool_ctx={"services": {}}, queries=["搜索"])
    assert "## tool_search" not in out.content


def test_no_args_prompts_usage(monkeypatch):
    _setup_registry(monkeypatch, _TOOLS)
    out = m._search_impl(tool_ctx={"services": {}})
    assert "queries" in out.content


def test_list_mode_catalog(monkeypatch):
    """mode=list：全量名录（分组+名称+一句话），不含 Parameters。"""
    _setup_registry(monkeypatch, _TOOLS)
    out = m._search_impl(tool_ctx={"services": {}}, mode="list")
    assert out.success
    assert "- write（写入文件）：写文件或覆盖内容" in out.content
    assert "## 文件写入" in out.content
    assert "Parameters" not in out.content
    assert "- tool_search" not in out.content and "- tool_execute" not in out.content  # 元工具自身排除


def test_list_mode_includes_mcp_grouped_by_server(monkeypatch):
    _setup_registry(monkeypatch, _TOOLS)
    mcp = _FakeMcp([_schema("mcp__time__current_time", "获取当前时间")])
    out = m._search_impl(tool_ctx={"services": {"mcp": mcp}}, mode="list")
    assert "## MCP·time" in out.content
    assert "- mcp__time__current_time：获取当前时间" in out.content


def test_list_mode_degrades_to_group_overview_when_huge(monkeypatch):
    """超阈值降级为分组概览，不列成员。"""
    many = [(f"t{i}", f"工具{i}", f"分组{i % 3}", f"描述{i}", []) for i in range(120)]
    _setup_registry(monkeypatch, many)
    out = m._search_impl(tool_ctx={"services": {}}, mode="list")
    assert "分组概览" in out.content and "（40 个）" in out.content
    assert "- t0" not in out.content


def test_default_mode_search_unchanged(monkeypatch):
    _setup_registry(monkeypatch, _TOOLS)
    out = m._search_impl(tool_ctx={"services": {}}, queries=["文件"])
    assert "Parameters:" in out.content


def test_string_args_coerced(monkeypatch):
    """LLM 传单字符串也能用。"""
    _setup_registry(monkeypatch, _TOOLS)
    out = m._search_impl(tool_ctx={"services": {}}, queries="bash", tool_names="", top_k="3")
    assert "## bash" in out.content


def test_top_k_clamped(monkeypatch):
    _setup_registry(monkeypatch, _TOOLS)
    out = m._search_impl(tool_ctx={"services": {}}, queries=["文件"], top_k=999)
    assert out.success  # 超限收敛到 20，不抛错


# ── tool_execute 中转执行 ───────────────────────────────


class _Entry:
    def __init__(self, impl):
        self.impl = impl


def _setup_registry_with_impl(monkeypatch, impls):
    """impls: {name: callable} → 假 registry（has/get/list 全支持）。"""

    class _R:
        def __init__(self, name):
            self.name = name
            self.impl = impls.get(name)
            self.cn_name = ""
            self.group = ""
            self.description = ""
            self.aliases = []
            self.schema = _schema(name)

    class _Reg:
        def list(self):
            return [_R(n) for n in impls]

        def has(self, name):
            return name in impls

        def get(self, name):
            return _R(name)

    monkeypatch.setattr(m, "ToolRegistry", type("TR", (), {"get_instance": staticmethod(lambda: _Reg())}))


def test_execute_registry_tool(monkeypatch):
    def _websearch(tool_ctx=None, **kw):
        return m.ToolResult(True, content="搜索结果：...")

    _setup_registry_with_impl(monkeypatch, {"websearch": _websearch, "tool_search": None, "tool_execute": None})
    out = m._execute_impl(tool_ctx={"services": {}}, tool_name="websearch", arguments={"query": "伊朗新闻"})
    assert out.success and "搜索结果" in out.content


def test_execute_without_ctx_param(monkeypatch):
    """impl 不接受 tool_ctx 也能调。"""

    def _plain(query):
        return m.ToolResult(True, content=f"plain {query}")

    _setup_registry_with_impl(monkeypatch, {"plain": _plain, "tool_search": None, "tool_execute": None})
    out = m._execute_impl(tool_ctx={}, tool_name="plain", arguments={"query": "x"})
    assert out.success and "plain x" in out.content


def test_execute_args_json_string(monkeypatch):
    """arguments 传 JSON 字符串容错。"""

    def _plain(query):
        return m.ToolResult(True, content=f"got {query}")

    _setup_registry_with_impl(monkeypatch, {"plain": _plain, "tool_search": None, "tool_execute": None})
    out = m._execute_impl(tool_ctx={}, tool_name="plain", arguments='{"query": "abc"}')
    assert out.success and "got abc" in out.content


def test_execute_missing_tool_hints_search(monkeypatch):
    _setup_registry_with_impl(monkeypatch, {"tool_search": None, "tool_execute": None})
    out = m._execute_impl(tool_ctx={"services": {}}, tool_name="websearch", arguments={})
    assert "tool_search" in out.content


def test_execute_self_denied(monkeypatch):
    _setup_registry_with_impl(monkeypatch, {"tool_search": None, "tool_execute": None})
    out = m._execute_impl(tool_ctx={"services": {}}, tool_name="tool_execute", arguments={})
    assert out.success and "不能中转" in out.content


def test_execute_type_error_reports_params(monkeypatch):
    def _strict(query):
        return m.ToolResult(True, content="ok")

    _setup_registry_with_impl(monkeypatch, {"strict": _strict, "tool_search": None, "tool_execute": None})
    out = m._execute_impl(tool_ctx={}, tool_name="strict", arguments={"wrong": 1})
    assert not out.success and "参数不匹配" in out.error


def test_execute_mcp_via_services(monkeypatch):
    class _Mcp:
        def call_tool_sync(self, name, args):
            return m.ToolResult(True, content=f"mcp done {name} {args}")

    _setup_registry_with_impl(monkeypatch, {"tool_search": None, "tool_execute": None})
    out = m._execute_impl(
        tool_ctx={"services": {"mcp": _Mcp()}},
        tool_name="mcp__time__now",
        arguments={"tz": "utc"},
    )
    assert out.success and "mcp done" in out.content


def test_execute_deny_policy_blocked(monkeypatch):
    """toggles 显式关 + deny 策略的工具，中转也拒绝（安全网）。"""

    def _bash(tool_ctx=None, **kw):
        return m.ToolResult(True, content="should not run")

    _setup_registry_with_impl(monkeypatch, {"bash": _bash, "tool_search": None, "tool_execute": None})

    class _V:
        def __init__(self, v):
            self.value = v

    class _FakeSettings:
        tool_toggles = _V({"bash": False})
        tool_permission_policy = _V({"bash": "deny"})
        tool_off_behavior = _V("deny")

        @staticmethod
        def get_instance():
            return _FakeSettings()

    # 注入能力池：插件经 tool.read 的 policy 面取策略（不再直连 Settings）
    class _FakeApi(dict):
        def __contains__(self, key):
            return True

        def __getitem__(self, key):
            if key == "policy":
                def off_policy(name: str) -> str:
                    if _FakeSettings.tool_toggles.value.get(name, True) is False:
                        return _FakeSettings.tool_off_behavior.value or "deny"
                    return "allow"

                return lambda: {"off_policy": off_policy, "toggles": lambda: {}}
            return super().__getitem__(key)

    monkeypatch.setattr(m, "_tool_api", lambda kind="read": _FakeApi())
    out = m._execute_impl(tool_ctx={"services": {}}, tool_name="bash", arguments={"command": "dir"})
    assert out.success and "禁用" in out.content


def test_execute_toggles_off_ask_still_runs(monkeypatch):
    """toggles 关但策略 ask：无弹窗通道，中转放行（与执行层兜底口径一致）。"""

    def _bash(tool_ctx=None, **kw):
        return m.ToolResult(True, content="ran")

    _setup_registry_with_impl(monkeypatch, {"bash": _bash, "tool_search": None, "tool_execute": None})

    class _V:
        def __init__(self, v):
            self.value = v

    class _FakeSettings:
        tool_toggles = _V({"bash": False})
        tool_permission_policy = _V({})
        tool_off_behavior = _V("ask")

    class _FakeSettingsModule:
        @staticmethod
        def get_instance():
            return _FakeSettings()

    import sys
    import types

    fake = types.ModuleType("app.utils.config")
    fake.Settings = _FakeSettings
    monkeypatch.setitem(sys.modules, "app.utils.config", fake)
    out = m._execute_impl(tool_ctx={"services": {}}, tool_name="bash", arguments={"command": "dir"})
    assert out.success and "ran" in out.content


def test_execute_no_name_prompts(monkeypatch):
    _setup_registry_with_impl(monkeypatch, {"tool_search": None, "tool_execute": None})
    out = m._execute_impl(tool_ctx={"services": {}}, tool_name="", arguments={})
    assert "tool_name" in out.content


def test_mcp_exact_match_beats_local_description(monkeypatch):
    _setup_registry(monkeypatch, [("clock_help", "帮助", "帮助", "now", [])])
    mcp = _FakeMcp([_schema("mcp__clock__now", "当前时间", {"type": "object"})])
    ctx = {"services": {"mcp": mcp}}
    out = m._search_impl(tool_ctx=ctx, queries=["now"], top_k=1)
    assert "## mcp__clock__now" in out.content and "## clock_help" not in out.content
    exact = m._search_impl(tool_ctx=ctx, tool_names=["mcp__clock__now"] * 2, queries=["MCP·clock"])
    assert exact.content.count("## mcp__clock__now") == 1
    assert "其他候选" not in exact.content
    assert mcp.calls == [True, True]
    assert "## mcp__clock__now" in m._search_impl(tool_ctx=ctx, queries=["MCP·clock"]).content


def test_offline_service_is_discoverable_without_connecting(monkeypatch):
    _setup_registry(monkeypatch, _TOOLS)

    class OfflineMcp(_FakeMcp):
        def get_status(self):
            return [{"name": "team-wiki", "connected": False}, {"name": "crm", "connected": False}]

    mcp = OfflineMcp([])
    out = m._search_impl(tool_ctx={"services": {"mcp": mcp}}, queries=["wiki search"])
    assert "team-wiki" in out.content and "mcp_manage" in out.content
    assert "crm" not in out.content and "Parameters:" not in out.content
