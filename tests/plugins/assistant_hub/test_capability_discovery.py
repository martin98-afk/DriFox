"""跨来源的能力检索、排序、隔离和渐进披露。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from drifox_zero import sdk
from plugins.tool_backend.toolkit.registry import ToolRegistry
from plugins.assistant_hub.tools import tool_search_tools as search


def schema(name, description):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": {"private_schema": {"enum": ["x"] * 4000}}},
        },
    }


@pytest.fixture
def catalog(monkeypatch):
    reg = ToolRegistry()
    read = Mock(wraps=reg.list)
    api = {"get": reg.get, "version": reg.version, "list": read}
    monkeypatch.setattr(search, "_tool_api", lambda kind: api)
    monkeypatch.setattr(search, "normalize_tool_name", lambda s: s)
    monkeypatch.setattr(sdk, "get_local_skills", lambda project_dir: [])
    search._local_index.cache_clear()
    search._dynamic_index.cache_clear()

    def add(name, desc="", detail="", **options):
        assert reg.register(
            name, schema(name, detail or desc), source="plugin:test", danger="safe", description=desc, **options
        )

    yield SimpleNamespace(add=add, read=read, reg=reg)
    search._local_index.cache_clear()
    search._dynamic_index.cache_clear()


def discover(task, ctx=None, **kw):
    result = search._search_impl(ctx, mode="discover", queries=task, **kw)
    assert result.success, result.error
    return result.content


def test_combine_across_sources_in_task_order(catalog, monkeypatch):
    catalog.add("skill")
    catalog.add("websearch", "查询网络")
    catalog.add("team_send", "发送给团队")
    catalog.add("read", "读取报告")
    monkeypatch.setattr(
        sdk,
        "get_local_skills",
        lambda project_dir: [
            dict(name="report", qualified_name="office:report", description="生成销售报告", path="secret/path")
        ],
    )
    mcp = Mock()
    mcp.get_tool_schemas.return_value = [schema("mcp__crm__sales", "查询销售数据")]
    mcp.get_discovery_status.return_value = []
    ctx = {"services": {"mcp": mcp}}
    result = discover("帮我查询销售数据，然后生成销售报告，并发送给团队", ctx, top_k=3)
    assert result.index("mcp__crm__sales") < result.index('skill(name="office:report")') < result.index("team_send")
    assert result.count("步骤 ") == 3
    assert "private_schema" not in result and "secret/path" not in result
    assert len(result) < 400
    mcp.get_tool_schemas.assert_called_once_with(include_ephemeral=True)
    mcp.connect.assert_not_called()
    assert "office:report" in search._search_impl(ctx, queries=["生成销售报告"], top_k=1).content
    mcp.get_tool_schemas.return_value = []
    assert "mcp__crm__sales" not in discover("查询销售数据", ctx)


def test_weighted_relevance_and_language(catalog):
    catalog.add("generic", "查询数据 " * 80)
    catalog.add("invoiceLookup", "find invoice data", aliases=["BillFinder"])
    catalog.add("BillFinder", "无关")
    catalog.add("shell", "执行命令", detail="执行构建、测试、git 和环境探测命令。其他场景用不同工具。")
    catalog.add("test_guide", "如何编写测试")
    catalog.add("manage", "管理技能", cn_name="每轮结束时提醒")
    for query, name in [
        ("请帮我查询发票数据", "invoiceLookup"),
        ("ｉｎｖｏｉｃｅＬｏｏｋｕｐ", "invoiceLookup"),
        ("invoice lookup", "invoiceLookup"),
        ("billfinder", "BillFinder"),
        ("帮我运行测试", "shell"),
        ("请在每轮结束时提醒我写日记", "manage"),
    ]:
        assert f"[工具] {name}" in discover(query, top_k=1), query
    catalog.reg.unregister("BillFinder")
    assert "invoiceLookup" in discover("billfinder", top_k=1)


def test_index_reuse_reload_and_role_filter_before_paging(catalog):
    catalog.add("private", "稀有矿物", team_only=True)
    catalog.add("hidden", "稀有矿物")
    catalog.add("public", "稀有矿物")
    ctx = {"denied_tools": ["hidden"]}
    assert "public" in discover("稀有矿物", ctx, top_k=1)
    assert "private" in discover("稀有矿物", {"team_window_id": "id"}, top_k=1)
    assert "hidden" in discover("稀有矿物")
    catalog.read.assert_called_once()
    catalog.reg.unregister("public")
    assert "未找到" in discover("稀有矿物", ctx)
    catalog.add("public", "天文观测")
    assert "public" in discover("天文观测", ctx)
    assert "未找到" in discover("稀有矿物", ctx)
    assert catalog.read.call_count == 3


def test_agent_and_skill_visibility_are_live(catalog, monkeypatch):
    catalog.add("skill")
    catalog.add("subagent")
    manager = Mock()
    manager.list_subagents.return_value = [
        SimpleNamespace(name="auditor", display_name="账本审查", description="审查凭证", prompt="private_prompt")
    ]
    skills = Mock(side_effect=lambda project_dir: [dict(name=project_dir, description="账本审查")])
    monkeypatch.setattr(sdk, "get_local_skills", skills)
    ctx = {"capabilities": {"agent.read": manager}, "workdir": "alpha"}
    result = discover("账本审查", ctx)
    assert 'subagent(agent="auditor"' in result and 'skill(name="alpha")' in result
    assert "private_prompt" not in result
    manager.list_subagents.assert_called_once_with(include_hidden=False)
    ctx.update(workdir="beta", denied_tools=["subagent"])
    result = discover("账本审查", ctx)
    assert "beta" in result and "alpha" not in result and "auditor" not in result
    ctx.update(denied_tools=["skill", "subagent_list"])
    assert "未找到" in discover("账本审查", ctx)
    assert skills.call_count == 2 and manager.list_subagents.call_count == 1


def test_offline_metadata_is_only_a_hint(catalog):
    catalog.add("mcp_manage")
    mcp = Mock()
    mcp.get_tool_schemas.return_value = []
    mcp.get_discovery_status.return_value = [
        dict(name="acct", onDemand=True, search_terms=[("mcp__acct__invoices", "发票归档 private_summary")])
    ]
    ctx = {"services": {"mcp": mcp}}
    result = discover("我要归档发票", ctx)
    assert 'mcp_manage(action="enable", name="acct")' in result
    assert "private_summary" not in result and "mcp__acct__invoices" not in result
    for denied in ("mcp", "mcp_manage", "mcp__acct__invoices"):
        assert "acct" not in discover("发票归档", {**ctx, "denied_tools": [denied]})
    mcp.connect.assert_not_called()
    mcp.get_discovery_status.return_value[0].update(state="auth_expired")
    assert 'action="list"' in discover("发票归档", ctx)
    mcp.get_discovery_status.return_value = []
    assert "acct" not in discover("发票归档", ctx)


def test_bounded_unique_pages_and_missing_steps(catalog):
    for i in range(17):
        catalog.add(f"book{i:02}", "书目摘要" * 250)
    result = discover(["书目", "无关短语", "摘要"], top_k=100)
    assert result.count("[工具]") == 8 and len(result) <= 2400
    assert "步骤 2 无关短语（本页无独立候选）" in result
    assert "page=2" in result
    pages = [result] + [discover(["书目", "无关短语", "摘要"], top_k=100, page=i) for i in (2, 3)]
    for i in range(17):
        assert "".join(pages).count(f"book{i:02}") == 1
    assert "page=4" not in pages[-1]
    assert not search._search_impl(mode="discover", tool_names=["book01"]).success


def test_unavailable_catalog_does_not_block_local_tools(catalog, monkeypatch):
    catalog.add("skill")
    catalog.add("local", "天文观测")
    monkeypatch.setattr(sdk, "get_local_skills", Mock(side_effect=RuntimeError("unavailable")))
    mcp = Mock()
    mcp.get_tool_schemas.side_effect = TimeoutError
    assert "local" in discover("天文观测", {"services": {"mcp": mcp}})


def test_discovery_avoids_generic_action_only_hits(catalog):
    catalog.add("websearch", "查询网络")
    catalog.add("create_user", "创建用户")
    catalog.add("write_report", "生成报告")
    result = discover("查找发票，然后生成报告")
    assert "本页无独立候选" in result and "write_report" in result
    assert "websearch" not in result and "create_user" not in result
    assert "websearch" in discover("查询")
    catalog.add("billing", "发票归档")
    assert "billing" in discover("查询发票")
    assert "websearch" not in discover("查询发票")


def test_step_limit_and_english_compound_query(catalog):
    catalog.add("invoiceLookup", "find invoices")
    catalog.add("notify", "send email")
    result = discover("find invoices and send email", top_k=2)
    assert result.index("invoiceLookup") < result.index("步骤 2") < result.index("notify")
    for queries in (["x" * 513], ["x"] * 9, ["、".join(map(str, range(9)))]):
        assert not search._search_impl(mode="discover", queries=queries).success


def test_discovery_to_forwarded_execution(monkeypatch, catalog):
    """用宿主中转解析和执行器串联两步，不连接模型或网络。"""
    import json
    import re

    import plugins.tool_backend.toolkit
    from plugins.tool_backend.loaders.plugin_tool_loader import _PluginRegistryProxy
    from tests.core.test_tool_resources_plugin_dispatch import _new_resources

    monkeypatch.setattr(ToolRegistry, "_instance", catalog.reg)
    monkeypatch.setattr(plugins.tool_backend.toolkit, "_plugin_tools_loaded", True)
    search.register(_PluginRegistryProxy(catalog.reg, "assistant_hub"))
    calls = []

    def fetch(tool_ctx):
        calls.append("fetch")
        return sdk.ToolResult(True, content="173")

    def render(tool_ctx, amount):
        calls.append("render")
        return sdk.ToolResult(True, content=f"合计 {amount}")

    for name, description, impl, properties in [
        ("find_sales", "查询销售额", fetch, {}),
        ("sales_report", "生成销售报告", render, {"amount": {"type": "string"}}),
    ]:
        definition = schema(name, description)
        definition["function"]["parameters"] = {"type": "object", "properties": properties}
        assert catalog.reg.register(name, definition, impl=impl, danger="safe", source="plugin:test")
    executor = _new_resources()
    result = executor.bind("tool_search")({"mode": "discover", "queries": ["查询销售额，然后生成销售报告"], "top_k": 2})
    assert result.success, result.error
    names = re.findall(r"\[工具\] (\w+)", result.content)
    assert names == ["find_sales", "sales_report"]
    assert calls == []
    arguments = {}
    definitions = [json.loads(line) for line in re.findall(r"^参数定义 (.+)$", result.content, re.M)]
    assert definitions == [catalog.reg.get(name).schema["function"]["parameters"] for name in names]
    for name, params in zip(names, definitions, strict=True):
        assert arguments.keys() == params["properties"].keys()
        target = catalog.reg.resolve_forwarded_call(
            {
                "function": {
                    "name": "tool_execute",
                    "arguments": {"tool_name": name, "arguments": arguments},
                }
            }
        )["function"]
        output = executor.bind(target["name"])(json.loads(target["arguments"]))
        assert output.success, output.error
        arguments = {"amount": output.content}
    assert calls == ["fetch", "render"]
    assert arguments["amount"] == "合计 173"


def test_exact_alias_index_rechecks_ambiguity_permission_and_reload(catalog):
    catalog.add("first", aliases=["Shared", "SHARED"])
    catalog.add("other")
    visible = {"first"}
    checked = []

    def allow(name):
        checked.append(name)
        return name in visible

    def lookup():
        return search._search_impl({"allow_deferred": allow}, tool_names=["shared", "SHARED"]).content

    assert "## first" in lookup()
    visible.clear()
    assert "## first" not in lookup()
    assert "other" not in checked and catalog.read.call_count == 1
    catalog.add("second", aliases=["Shared"])
    visible.update(("first", "second"))
    assert "没有找到" in lookup()
    visible.remove("second")
    assert "## first" in lookup()
    catalog.reg.unregister("first")
    visible.add("second")
    assert "## second" in lookup() and catalog.read.call_count == 3


def test_exact_mcp_only_checks_requested_name_and_refreshes(catalog):
    name = "mcp__test__item99"
    mcp = Mock()
    mcp.get_tool_schemas.return_value = [schema(f"mcp__test__item{i}", "查询") for i in range(100)]
    mcp.get_discovery_status.return_value = []
    checked = []
    ctx = {"services": {"mcp": mcp}, "allow_deferred": lambda n: checked.append(n) or True}
    assert name in search._search_impl(ctx, tool_names=[name]).content
    assert [n for n in checked if n.startswith("mcp__")] == [name]
    ctx["allow_deferred"] = lambda n: n != name
    assert name not in search._search_impl(ctx, tool_names=[name]).content
    mcp.get_tool_schemas.return_value = []
    assert name not in search._search_impl({"services": {"mcp": mcp}}, tool_names=[name]).content


def test_short_offline_service_name_survives_without_actionable_result(catalog):
    catalog.add("mcp_manage")
    mcp = Mock()
    mcp.get_tool_schemas.return_value = []
    mcp.get_discovery_status.return_value = [dict(name="x", onDemand=True)]
    ctx = {"services": {"mcp": mcp}}
    assert 'mcp_manage(action="enable", name="x")' in discover("x", ctx)
    assert "未找到" in discover("x", {**ctx, "denied_tools": ["mcp"]})
    mcp.connect.assert_not_called()


def test_discovery_only_inlines_complete_top_definitions(catalog):
    for name in ("lookup_one", "lookup_two", "lookup_three"):
        catalog.add(name, "找票据")
        catalog.reg.get(name).schema["function"]["parameters"] = {
            "type": "object",
            "properties": {"reference": {"type": "string"}},
            "required": ["reference"],
        }
    first = discover("找票据", top_k=2)
    assert first.count("参数定义 ") == 1 and '"required":["reference"]' in first
    assert "参数定义 " not in discover("找票据", top_k=2, page=2)
    for entry in catalog.reg.list():
        entry.schema["function"]["parameters"]["properties"]["reference"]["enum"] = ["secret"] * 10000
    assert "secret" not in discover("找票据", top_k=2)


def test_discovery_reserves_room_for_all_steps_and_rejects_broken_parameters():
    import json

    steps = ["流程" * 12 for _ in range(8)]
    matches = []
    for i in range(8):
        item = schema(f"tool{i}_" + "a" * 148, "查询统计信息" * 8)
        params = {"type": "object", "properties": {"field": {"type": "string", "description": "参数" * 60}}}
        item["function"]["parameters"] = params
        matches.append((i + 1, "tool", item))
    matches[0][2]["function"]["parameters"]["invalid"] = float("nan")
    text = search._discover_result(matches, True, 1, steps).content
    assert len(text) <= 2400 and text.endswith("下一页 page=2")
    assert text.count("[工具]") == 8 and "NaN" not in text
    encoded = [line.removeprefix("参数定义 ") for line in text.splitlines() if line.startswith("参数定义 ")]
    expected = matches[-1][2]["function"]["parameters"]
    assert encoded and all(json.loads(value) == expected for value in encoded)


def test_catalog_weights_do_not_leak_between_similar_tools(monkeypatch):
    from plugins.tool_backend.toolkit.capability_index import CapabilityIndex, _tokens

    monkeypatch.delenv("DRIFOX_CAPABILITY_ENCODER", raising=False)
    assert list(_tokens("getID2Code_v3 THE test-Repo / doIt")) == ["get", "id2", "code", "v3", "test", "repo", "do"]
    assert list(_tokens("Ｆｉｌｅ_查询工单")) == ["file", "查询", "询工", "工单"]
    description = "file file file file"
    rows = [
        ("tool", "fileFile", ("file_file", "file_file"), "file", description),
        ("tool", "other", (), "file", description),
        ("tool", "next", ("file",) * 70, "group", description),
        ("tool", "last", (), "group", "file"),
    ]
    index = CapabilityIndex(rows)
    # 描述最多计两次。组名逐词、每个别名和名称各自去重，低八位在 255 饱和。
    assert list(index.postings["file"]) == [18, 256 + 3, 512 + 255, 768 + 1]
    assert list(index.postings["=file_file"]) == [1]
    assert list(index.lengths) == [5, 5, 7, 4]
    assert index.total == sum(index.lengths)


@pytest.mark.parametrize("strict", [True, False])
def test_direct_scoring_preserves_scores_and_order(monkeypatch, strict):
    from plugins.tool_backend.toolkit.capability_index import CapabilityIndex

    monkeypatch.delenv("DRIFOX_CAPABILITY_ENCODER", raising=False)
    rows = [("tool", f"desk_{i}", (), "alpha", "gamma beta" if i % 2 else "gamma") for i in range(600)]
    local = CapabilityIndex(rows)
    remote = CapabilityIndex([("mcp", "remote", (), "", "alpha")])

    def ranked():
        scores = {}
        order = local.rank("alpha gamma beta", remote, relevance=scores, strict=strict, use_dense=False)
        return order, list(scores.items())

    assert local._unique_names
    fast = ranked()
    assert len(fast[0]) == (300 if strict else 601)
    monkeypatch.setattr(local, "_unique_names", False)
    assert ranked() == fast


def test_repeated_keys_use_best_score_within_each_concept(monkeypatch):
    from plugins.tool_backend.toolkit.capability_index import CapabilityIndex

    monkeypatch.delenv("DRIFOX_CAPABILITY_ENCODER", raising=False)
    row = ("tool", "desk", (), "", "alpha beta")
    peer = ("tool", "peer", (), "", "alpha beta")
    same = CapabilityIndex([row, row, peer])
    assert not same._unique_names
    for local, other in ((same, CapabilityIndex([])), (CapabilityIndex([row]), CapabilityIndex([row, peer]))):
        scores = {}
        order = local.rank("alpha beta", other, relevance=scores, use_dense=False)
        assert order == [("tool", "desk"), ("tool", "peer")]
        assert scores[order[0]] == scores[order[1]]


def test_namespace_catalog_preserves_sources_and_rechecks_access(catalog):
    catalog.add("docs", "查询文档", group="资料")
    catalog.add("hidden", "敏感内容", group="内部")
    catalog.add("team_task", "团队内部", group="团队", team_only=True)
    mcp = Mock()
    mcp.get_tool_schemas.return_value = [schema("mcp__office__docs", "在线文档")]
    ctx = {"services": {"mcp": mcp}, "denied_tools": ["hidden"]}

    def listing(namespace, **kw):
        return search._search_impl(ctx, mode="list", namespace=namespace, **kw).content

    summary = listing("*")
    assert "plugin:test（1 个）" in summary and "mcp:office（1 个）" in summary
    assert "hidden" not in summary and "内部" not in summary and "private_schema" not in summary
    assert "mcp:office" not in listing("*", queries=["资料"])
    assert "在线文档" in listing("mcp:office") and "mcp__office__docs" not in listing("plugin:test")
    assert "mcp:office" not in listing("*", group="资料")
    ctx["allow_deferred"] = lambda name: name != "docs"
    ctx["denied_tools"].append("mcp")
    assert "共 0 个" in listing("*")
    mcp.connect.assert_not_called()


def test_current_catalog_hints_follow_visibility(catalog):
    for name in ("manage_skill", "skill", "manage_capabilities", "mcp_manage", "plugin_workspace"):
        catalog.add(name, group="local")
    for n in range(search._LIST_GROUP_THRESHOLD):
        catalog.add(f"other_{n}", group="extra")
    visible = search._search_impl({}, mode="list").content
    assert "当前会话入口" in visible and "常用技能" in visible and "mcp_manage" in visible
    ctx = {"denied_tools": ["mcp", "manage_capabilities"], "allow_deferred": lambda n: n != "plugin_workspace"}
    limited = search._search_impl(ctx, mode="list").content
    assert "manage_skill" in limited
    assert all(key not in limited for key in ("manage_capabilities", "plugin_workspace", "mcp_manage"))
    assert "当前会话入口" not in search._search_impl({}, mode="list", group="local").content


def test_pending_mcp_never_recommends_duplicate_start(catalog):
    catalog.add("mcp_manage")
    mcp = Mock()
    mcp.get_tool_schemas.return_value = []
    ctx = {"services": {"mcp": mcp}}
    for flags in (dict(state="connecting"), dict(busy=True, can_recover=True)):
        mcp.get_discovery_status.return_value = [dict(name="notes", onDemand=True, **flags)]
        assert 'mcp_manage(action="list")' in discover("notes", ctx)
        assert "enable" not in search._search_impl(ctx, mode="list").content
    mcp.connect.assert_not_called()
