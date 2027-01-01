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

    monkeypatch.setattr(
        m,
        "ToolRegistry",
        type("TR", (), {"get_instance": staticmethod(lambda: _Reg())}),
        raising=False,
    )


_TOOLS = [
    ("write", "写入文件", "文件写入", "写文件或覆盖内容", ["写文件"]),
    ("websearch", "网络搜索", "网络", "联网搜索资料", []),
    ("bash", "终端命令", "终端与后台", "执行 shell 命令", []),
    ("read", "读文件", "文件读取", "读取文件内容", []),
]


def test_schema_path_repeating_the_exact_name_reads_the_root(monkeypatch):
    _setup_registry(monkeypatch, _TOOLS)
    exact = m._search_impl(tool_names=["read"])
    repeated = m._search_impl(tool_names=["read"], schema_path="read")
    assert repeated.success and repeated.content == exact.content
    assert not m._search_impl(tool_names=["read"], schema_path="write").success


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


def test_forwarding_preserves_wire_call_and_uses_native_target(monkeypatch):
    import json
    from plugins.tool_backend.toolkit.registry import ToolRegistry
    from plugins.tool_backend.toolkit.tool_name_mapper import ToolNameMapper
    reg = ToolRegistry()
    monkeypatch.setattr(ToolNameMapper, "to_native", staticmethod(lambda n: {"lookup": "docs"}.get(n, n)))
    from plugins.tool_backend.loaders.plugin_tool_loader import _PluginRegistryProxy
    m.register(_PluginRegistryProxy(reg, "assistant_hub"))
    reg.register("docs", _schema("docs"), source="plugin:docs", danger="safe")
    for name, native in [("lookup", "docs"), ("mcp__docs__search", "mcp__docs__search")]:
        call = {"id": "123", "function": {"name": "tool_execute", "arguments": json.dumps(
            {"tool_name": name, "arguments": '{"query":"example"}'}
        )}}
        resolved = reg.resolve_forwarded_call(call)
        assert resolved["id"] == call["id"]
        assert resolved["function"]["name"] == native
        assert json.loads(resolved["function"]["arguments"]) == {"query": "example"}
        assert call["function"]["name"] == "tool_execute"


def test_forwarding_fails_closed_without_host_or_valid_target():
    from plugins.tool_backend.toolkit.registry import ToolRegistry

    reg = ToolRegistry()
    from plugins.tool_backend.loaders.plugin_tool_loader import _PluginRegistryProxy
    m.register(_PluginRegistryProxy(reg, "assistant_hub"))
    for payload in ({"tool_name": "tool_execute"}, {"tool_name": "absent"}, {"arguments": 5}, "invalid"):
        call = {"id": "123", "function": {"name": "tool_execute", "arguments": payload}}
        assert reg.resolve_forwarded_call(call) is call
    assert not m._execute_impl(tool_name="docs", arguments={}).success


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


def test_search_preserves_complete_best_definition_and_large_exact_lookup(monkeypatch):
    import json
    _setup_registry(monkeypatch, [])
    schemas = [_schema("mcp__wiki__" + n, "wiki docs " + n,
                       {"type": "object", "properties": {"entry": {"description": n * 150}}}) for n in ["find", "list"]]
    ctx = {"services": {"mcp": _FakeMcp(schemas)}}
    compact = m._search_impl(ctx, queries=["wiki"]).content
    assert compact.count("Parameters:") == 1 and "## mcp__wiki__list" in compact
    params = json.loads(compact.split("```json\n")[1].split("\n```")[0])
    assert params == schemas[0]["function"]["parameters"]
    monkeypatch.setattr(m, "_MAX_OUTPUT_CHARS", 200)
    deferred = m._search_impl(ctx, tool_names=[s["function"]["name"] for s in schemas]).content
    assert "```" not in deferred and all(s["function"]["name"] in deferred for s in schemas)
    exact = m._search_impl(ctx, tool_names=["mcp__wiki__find"]).content
    assert json.loads(exact.split("```json\n")[1].split("\n```")[0]) == params


def test_lazy_mcp_hint_excludes_disabled_and_denied(monkeypatch):
    _setup_registry(monkeypatch, [])

    class Services(_FakeMcp):
        def get_status(self):
            return [
                {"name": "wiki-lazy", "enabled": False, "onDemand": True},
                {"name": "wiki-closed", "enabled": False, "onDemand": False},
            ]

    ctx = {"services": {"mcp": Services([])}}
    hint = m._search_impl(ctx, queries=["wiki"]).content
    assert "wiki-lazy" in hint and "enable" in hint and "wiki-closed" not in hint
    for denied in ("mcp", "mcp_manage"):
        result = m._search_impl({**ctx, "denied_tools": [denied]}, queries=["wiki"])
        assert "wiki-lazy" not in result.content


def test_lazy_mcp_list_and_search_use_last_known_purpose_without_schema(monkeypatch):
    _setup_registry(monkeypatch, [("local_docs", "文档", "查询", "查工单", [])])

    class Services(_FakeMcp):
        def get_discovery_status(self):
            return [
                {"name": "support", "onDemand": True, "search_terms": [("mcp__support__find", "查工单 private")]},
                {"name": "broken", "onDemand": True, "state": "failed"},
            ]

    ctx = {"services": {"mcp": Services([])}}
    listing = m._search_impl(ctx, mode="list").content
    assert "support" in listing and "broken" in listing and "检查" in listing
    assert "support" not in m._search_impl({**ctx, "denied_tools": ["mcp_manage"]}, mode="list").content
    result = m._search_impl(ctx, queries=["查工单"]).content
    assert "local_docs" in result and "support" in result and "private" not in result
    assert "mcp__support__find" not in result
    exact = m._search_impl(ctx, tool_names=["mcp__support__find"]).content
    assert "mcp_manage" in exact and "enable" in exact and "Parameters:" not in exact
    broken = m._search_impl(ctx, queries=["broken"]).content
    assert "检查" in broken and "enable" not in broken


def test_catalog_paging_and_exact_lookup_beyond_preview(monkeypatch):
    tools = [(f"extra{i:05d}", "", "docs", "searchable", []) for i in range(1001)]
    _setup_registry(monkeypatch, tools)
    first = m._search_impl(mode="list", group="docs").content
    assert "page=2" in first and "extra01000" not in first
    assert "extra01000" in m._search_impl(mode="list", group="docs", page=51).content
    assert "extra01000" in m._search_impl(queries=["searchable"], page=201).content
    assert "Parameters:" in m._search_impl(tool_names=["extra01000"]).content


def test_large_definition_only_expands_when_requested(monkeypatch):
    _setup_registry(monkeypatch, [("large", "", "docs", "a" * 10000, [])])
    preview = m._search_impl(queries=["large"]).content
    assert "large" in preview and len(preview) < 500
    import json

    root = m._search_impl(tool_names=["large"]).content
    assert "/description" in root and len(root) < 500
    parts = []
    for page in range(1, 4):
        result = m._search_impl(tool_names=["large"], schema_path="/description", page=page)
        assert result.success and len(result.content) < 4000
        parts.append(result.content.split("长值片段\n")[1].split("\n下一页")[0])
    assert json.loads("".join(parts)) == "a" * 10000


def test_exact_name_never_substitutes_a_partial_match(monkeypatch):
    _setup_registry(monkeypatch, _TOOLS)
    assert "没有找到" in m._search_impl(tool_names=["web"]).content
    assert "## websearch" in m._search_impl(queries=["web"]).content


def test_team_membership_filters_discovery_and_exact_alias(monkeypatch):
    from types import SimpleNamespace

    reg = SimpleNamespace(
        name="shared", team_only=True, aliases=["shared_alias"], group="team",
        cn_name="", description="", schema=_schema("shared"),
    )
    api = {"list": lambda: [reg], "get": lambda n: reg if n == reg.name else None}
    monkeypatch.setattr(m, "_tool_api", lambda kind: api)
    for args in ({"mode": "list"}, {"queries": ["shared"]}, {"tool_names": ["shared"]}, {"tool_names": ["shared_alias"]}):
        assert "shared" not in m._search_impl({}, **args).content
        assert "shared" in m._search_impl({"team_window_id": "member"}, **args).content


def test_exact_native_does_not_scan_registry_or_connected_services(monkeypatch):
    from types import SimpleNamespace

    entry = SimpleNamespace(name="docs", schema=_schema("docs"))
    monkeypatch.setattr(m, "_tool_api", lambda kind: {"get": lambda n: entry})
    mcp = _FakeMcp([])
    assert "## docs" in m._search_impl({"services": {"mcp": mcp}}, tool_names=["docs"]).content
    assert not mcp.calls


def test_large_mcp_schema_can_be_explored_without_expanding_enum(monkeypatch):
    import json

    _setup_registry(monkeypatch, [])
    name = "mcp__support__find"
    choices = [f"value_{i:05d}" for i in range(5000)]
    params = {"type": "object", "properties": {"a/b~": {"type": "string", "enum": choices}}, "required": ["a/b~"]}
    ctx = {"services": {"mcp": _FakeMcp([_schema(name, "help", params)])}}

    def lookup(path="", page=1):
        return m._search_impl(ctx, tool_names=[name], schema_path=path, page=page)

    assert "/parameters" in lookup().content and "value_" not in lookup().content
    assert "/parameters/required" in lookup("/parameters").content
    assert "/parameters/properties/a~1b~0" in lookup("/parameters/properties").content
    pointer = "/parameters/properties/a~1b~0/enum"
    first = lookup(pointer)
    assert "page=2" in first.content and len(first.content) < 2000
    assert "value_04999" in lookup(pointer, 417).content
    exact = lookup(pointer + "/4999")
    assert json.loads(exact.content.split("```json\n")[1].split("\n```")[0]) == choices[-1]
    assert not lookup(pointer, 418).success
    assert not lookup(pointer + "/-1").success
    assert not lookup("/unknown").success


def test_multi_query_returns_distinct_leading_definitions_once(monkeypatch):
    import json

    _setup_registry(monkeypatch, _TOOLS)
    params = {"type": "object", "required": ["location"], "properties": {"location": {"type": "string"}}}
    remote = _schema("mcp__atlas__forecast", "weather", params)
    ctx = {"services": {"mcp": _FakeMcp([remote])}}
    result = m._search_impl(ctx, queries=["websearch", "weather"], tool_names=["read"], top_k=2)
    assert result.success and result.content.count("Parameters:") == 3
    assert "单查" not in result.content
    block = result.content.split("## mcp__atlas__forecast\n")[1]
    assert json.loads(block.split("```json\n")[1].split("\n```")[0]) == params
    restricted = m._search_impl({**ctx, "denied_tools": {"mcp"}}, queries=["websearch", "weather"])
    assert "forecast" not in restricted.content and "location" not in restricted.content


def test_multi_query_does_not_expand_duplicate_or_unrelated_alternatives(monkeypatch):
    _setup_registry(monkeypatch, _TOOLS)
    result = m._search_impl(queries=["文件", "文件"])
    assert "## read" in result.content and "## write" in result.content
    assert result.content.count("Parameters:") == 1
    assert m._search_impl(queries=["read", "bash"], top_k=1).content.count("Parameters:") == 1


def test_multi_query_never_crowds_out_candidates_or_truncates_json(monkeypatch):
    _setup_registry(monkeypatch, _TOOLS)
    params = {"type": "object", "properties": {"long": {"enum": ["value"] * 300}}}
    ctx = {"services": {"mcp": _FakeMcp([_schema("mcp__atlas__forecast", "weather", params)])}}
    monkeypatch.setattr(m, "_MAX_OUTPUT_CHARS", 400)
    result = m._search_impl(ctx, queries=["websearch", "weather", "bash"])
    assert result.success and len(result.content) <= 400
    assert all(f"## {name}\n" in result.content for name in ("websearch", "mcp__atlas__forecast", "bash"))
    assert result.content.count("Parameters:") == 2 and "enum" not in result.content
    assert "tool_names" in result.content


def test_late_schema_page_does_not_walk_whole_definition(monkeypatch):
    class Options(list):
        def __iter__(self):
            raise AssertionError("翻页不应遍历整份枚举")

    _setup_registry(monkeypatch, [])
    name = "mcp__test__large"
    options = Options(range(50000))
    params = {"type": "object", "properties": {"choice": {"enum": options}}}
    ctx = {"services": {"mcp": _FakeMcp([_schema(name, "choose", params)])}}
    result = m._search_impl(ctx, tool_names=[name], schema_path="/parameters/properties/choice/enum", page=4167)
    assert result.success and "/enum/49999  49999" in result.content
    assert "/enum/49991" not in result.content and "下一页" not in result.content
