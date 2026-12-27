"""执行器和工具检索快路径必须与完整分发、连接和参数契约一致。"""

import inspect
from functools import partial, wraps
from importlib import import_module
from types import SimpleNamespace

import pytest

from plugins.assistant_hub.tools import tool_search_tools as search
from plugins.tool_runtime.execution.tool_executor import _accepts_tool_context
from plugins.tool_runtime.toolkit.registry import ToolRegistry
from plugins.tool_runtime.toolkit.result import ToolResult
from tests.core.test_executor_mcp_dispatch import _FakeMcpConn, _FakeMcpManager, _new_executor
from tests.core.test_mcp_ephemeral import _FakeTool, _conn, mgr as mgr
from tests.core.test_tool_selection import setup as setup
from tests.core.test_capability_learning import lab as lab


def test_builtin_tools_only_project_required_legacy_services():
    registry = ToolRegistry()
    for module in (
        "system-core.tools.terminal_tools",
        "system-web.tools.web_tools",
        "system-interact.tools.interaction_tools",
        "system-question.tools.question_tools",
    ):
        proxy = SimpleNamespace(register=partial(registry.register, source=f"plugin:{module.split('.')[0]}"))
        import_module(f"plugins.{module}").register(proxy)
    for name in ("bash", "websearch", "webfetch", "skill", "manage_skill", "question"):
        entry = registry.get(name)
        assert entry and entry.metadata["legacy_services"] == ()
    manager = registry.get("mcp_manage")
    assert manager and manager.metadata["legacy_services"] == ("mcp",)


def test_context_detection_matches_signature():
    def modern(*args, tool_ctx=None, **kwargs):
        return tool_ctx

    def legacy(**kwargs):
        tool_ctx = kwargs
        return tool_ctx

    @wraps(modern)
    def wrapped(**kwargs):
        return modern(**kwargs)

    def custom(**kwargs):
        return kwargs

    custom.__dict__["__signature__"] = inspect.signature(modern)

    class Callable:
        def __call__(self, tool_ctx):
            return tool_ctx

    for fn in (modern, legacy, wrapped, custom, Callable(), partial(modern, 1), len):
        assert _accepts_tool_context(fn) == ("tool_ctx" in inspect.signature(fn).parameters)


@pytest.mark.usefixtures("isolated_tools")
def test_registered_tool_cannot_be_shadowed_by_connected_mcp():
    manager = _FakeMcpManager(
        connections={"docs": _FakeMcpConn([SimpleNamespace(name="local_lookup")])},
        call_result=ToolResult(True, content="remote"),
    )
    ex = _new_executor(manager)
    reg = ToolRegistry.get_instance()
    reg.register(
        "local_lookup",
        {"type": "function", "function": {"name": "local_lookup", "parameters": {"type": "object"}}},
        impl=lambda tool_ctx: ToolResult(True, content="local"),
        danger="safe",
        source="plugin:test",
    )
    assert ex.execute("local_lookup", {}).content == "local"
    assert ex.execute("mcp__docs__local_lookup", {}).content == "remote"
    reg.unregister("local_lookup")
    assert ex.execute("local_lookup", {}).content == "remote"


def test_named_mcp_only_materializes_matches_and_rechecks_connection(mgr, monkeypatch):
    class Unrelated:
        name = "other"

        @property
        def description(self):
            raise AssertionError("不应构造其他工具的定义")

    tool = _FakeTool("list__open", "find entries", {"type": "object", "required": ["key"]})
    conn = _conn("docs", enabled=False, tools=[Unrelated(), tool])
    mgr._connections["docs"] = conn
    name = "mcp__docs__list__open"
    assert not mgr.nested_target(name) and not mgr.get_named_tool_schemas([name], include_ephemeral=True)
    mgr._ephemeral.add("docs")
    assert not mgr.get_named_tool_schemas([name])
    rows = mgr.get_named_tool_schemas([name, name, "bad", "mcp__absent__other"], include_ephemeral=True)
    fn, expected = mgr.nested_target(name)
    assert rows == [{"type": "function", "function": fn}]
    assert expected == (name, conn.session, tool)
    monkeypatch.setattr(search, "_tool_api", lambda kind: {})
    ctx: dict = {"services": {"mcp": mgr}}
    result = search._search_impl(ctx, tool_names=[name])
    assert result.success and "find entries" in result.content and '"key"' in result.content
    ctx["allow_deferred"] = lambda n: n != name
    assert "find entries" not in search._search_impl(ctx, tool_names=[name]).content
    replacement = _FakeTool("list__open", "new definition")
    conn.tools = [replacement]
    assert mgr.nested_target(name)[1][2] is replacement
    conn.session = None
    assert not mgr.nested_target(name) and not mgr.get_named_tool_schemas([name], include_ephemeral=True)


@pytest.mark.usefixtures("isolated_tools")
def test_mcp_catalog_replacement_ambiguity_and_disconnect(mgr):
    conn = _conn("docs", enabled=True, tools=[_FakeTool("unique_name")])
    mgr._connections["docs"] = conn
    mgr._connected = True
    executor = _new_executor(mgr)
    recover = executor._try_recover_mcp_prefix
    assert recover("unique_name") == "mcp__docs__unique_name"
    conn.tools = [_FakeTool("changed"), _FakeTool("changed")]
    assert recover("unique_name") is None
    assert not mgr.get_named_tool_schemas(["mcp__docs__unique_name"])
    assert recover("changed") is None
    conn.tools = [_FakeTool("changed")]
    assert recover("docs__changed") == "mcp__docs__changed"
    conn.config["enabled"] = False
    assert recover("changed") is None and not mgr.nested_target("mcp__docs__changed")
    conn.tools = []
    conn.config["enabled"] = True
    assert not mgr.get_named_tool_schemas(["mcp__docs__changed"])


def test_native_multi_search_needs_no_model_and_keeps_both_definitions(setup):
    result = setup.call("tool_search", queries=["z_first", "z_second"])
    assert result.success and result.content.count("Parameters:") == 2
    assert "z_first" in result.content and "z_second" in result.content
    assert not setup.inputs and not setup.calls
    setup.events.selection.mode = "precise"
    setup.responses = ['{"pick":[1]}']
    setup.call("tool_search", queries=["z_first", "z_second"])
    assert len(setup.inputs) == 1


def test_symbols_inferred_and_repeated_names_do_not_duplicate_source(tmp_path):
    ft = import_module("plugins.system-core.tools.file_tools")
    ctx = {"workdir": str(tmp_path)}
    (tmp_path / "source.py").write_bytes(b"# noise\n" * 550 + b"def target(): return 42\n")
    for names in ("target", ["target", " target "]):
        result = ft._read_impl(ctx, path="source.py", symbols=names)
        assert result.success and result.data["text"].count("return 42") == 1
        assert "# noise" not in result.content and result.data["ref"]
        assert "1 个符号" in ft._make_file_preview("read")({"path": "source.py", "symbols": names})
    assert not ft._read_impl(ctx, path=".", symbols=["target"]).success
    for args in ({"symbols": [{}]}, {"mode": "bad"}, {"symbols": ["target"], "endline": 2}):
        result = ft._read_impl(ctx, path="source.py", **args)
        assert not result.success and "# noise" not in str(result)
