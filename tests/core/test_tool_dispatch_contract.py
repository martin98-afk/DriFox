"""真实 worker 的参数恢复、批次配对和空钩子快路径。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.conversation_engine.core.workers.chat_worker import OpenAIChatWorker
from plugins.conversation_engine.core.workers.subagent_worker import SubAgentExecutor
from plugins.tool_runtime.execution import tool_executor
from plugins.tool_runtime.execution.tool_call_parser import smart_parse_arguments
from plugins.tool_runtime.toolkit.registry import ToolRegistry
from plugins.tool_runtime.toolkit.tool_name_mapper import ToolNameMapper
from plugins.tool_runtime.toolkit.usage_hint import build_usage_hint
from tests.core.test_tool_executor_plugin_dispatch import _new_executor

pytestmark = pytest.mark.usefixtures("isolated_tools")


def call(index, raw, name="sample"):
    return {"id": str(index), "type": "function", "function": {"name": name, "arguments": raw}}


def register(name="sample", **options):
    params = {"type": "object", "required": ["key"], "properties": {"key": {"type": "string"}}}
    schema = {"type": "function", "function": {"name": name, "parameters": params}}
    assert ToolRegistry.get_instance().register(
        name, schema, impl=lambda **kw: kw["key"], source="plugin:test", danger="safe", **options
    )


@pytest.mark.parametrize(
    "raw",
    [
        '{"path":"x","description":"update","content":"partial',
        '{"path":"x","edits":[{"oldString":"a","newString":"b"},',
        '{"command":"first && second',
        '{"command":"one"}{"command":"two"}',
        '{"x":NaN}',
        '{"x":1e999}',
        r'{"x":"\ud800"}',
        '{"x":"\ud800"}',
        "{,}",
        "false",
        "null",
        "[]",
        '"abc"',
    ],
)
def test_incomplete_or_wrong_shape_never_reconstructed(raw):
    for name in ("write", "edit", "bash", "custom"):
        assert smart_parse_arguments(raw, name) is None


def test_lossless_repair():
    assert smart_parse_arguments('{"x":"a\nb\t", "y":[false,0], }', "sample") == {"x": "a\nb\t", "y": [False, 0]}
    assert smart_parse_arguments("  ", "sample") == {}
    assert smart_parse_arguments(r'{"content":"a\nb,}","path":"x"}', "write") == {"content": "a\nb,}", "path": "x"}


@pytest.mark.parametrize("serial", [True, False])
def test_bad_calls_never_execute_or_displace_siblings(serial):
    register(metadata={"ordered_calls": serial})
    executor = _new_executor()
    approve = Mock(return_value="allow")
    worker = OpenAIChatWorker([], [], {}, tool_executor=executor, permission_check_callback=approve)
    raw = ['{"key":"one"}', "null", {}, [], '{"key":"no-echo', '{"key":"two",}']
    worker._current_tool_calls = {str(i): call(i, arg) for i, arg in enumerate(raw)}
    rows = worker._execute_all_tools()
    assert [r["tool_call_id"] for r in rows] == list(worker._current_tool_calls)
    assert [r["success"] for r in rows] == [True, False, False, False, False, True]
    assert [r["content"] for r in rows if r["success"]] == ["one", "two"]
    assert "no-echo" not in rows[4]["content"]
    assert "key" in rows[2]["content"] and all(r["name"] == "sample" for r in rows)
    assert approve.call_count == 2 and not worker._tool_phase_marks


def test_subagent_cannot_fall_back_to_default_operation():
    executor = SimpleNamespace(execute=Mock(side_effect=AssertionError))
    child = SubAgentExecutor(
        task_id="child",
        agent_name="build",
        task_description="test",
        llm_config={},
        agent_manager=None,
        tool_executor=executor,
    )
    rows, _ = child._execute_tools([call(1, '{"bad":'), call(2, "null"), call(3, [])])
    assert [r["tool_call_id"] for r in rows] == ["1", "2", "3"]
    assert all(r["success"] is False for r in rows)
    executor.execute.assert_not_called()


def test_hint_prioritizes_actual_error_and_bounds_payload():
    register()
    params = ToolRegistry.get_instance().get("sample").schema["function"]["parameters"]
    params["properties"] = {f"x{i}": {"type": "string", "default": "unused" * 1000} for i in range(25)}
    params["properties"]["items"] = {"type": "array", "minItems": 1, "items": {"required": ["id"]}}
    params["properties"]["action"] = {"enum": ["list", "get"]}
    params["required"] = list(params["properties"])
    hint = build_usage_hint("sample", ["items", "action"])
    assert "minItems=1" in hint and "id" in hint and '"get"' in hint
    assert "unused" not in hint and "x0" not in hint and "[]" not in hint
    assert len(build_usage_hint("sample")) < 800


def test_alias_snapshot_is_shared_only_within_one_lookup(monkeypatch):
    reg = ToolRegistry.get_instance()
    register(aliases=["LookUp"])
    version = Mock(wraps=reg.version)
    monkeypatch.setattr(reg, "version", version)
    assert ToolNameMapper.native_names(["lookup", "LookUp", "sample", "mcp__tools__other"]) == {
        "sample",
        "mcp__tools__other",
    }
    assert version.call_count == 1
    reg.unregister("sample")
    register("new", aliases=["LookUp"])
    assert ToolNameMapper.native_names(["lookup"]) == {"new"}


def test_empty_hooks_and_live_subscription(monkeypatch):
    register()
    ex = _new_executor()
    active = set()
    hook = SimpleNamespace(has_event_rules=active.__contains__, trigger_event=Mock(return_value=[]))
    session = SimpleNamespace(session_id="sess-1", messages=[{"role": "user", "content": "latest"}])
    ex._backend = SimpleNamespace(hook_manager=hook, session_manager=True, get_current_session=lambda sid: session)
    monkeypatch.setattr(ex, "_resolve_session_workdir", lambda sid: "/wd")
    monkeypatch.setattr(ex, "_get_context_usage_info", Mock(return_value=(13, 100)))
    inputs = Mock(wraps=tool_executor._hook_tool_input)
    monkeypatch.setattr(tool_executor, "_hook_tool_input", inputs)
    assert ex.execute("sample", {"key": "ok"}).success
    inputs.assert_not_called()
    hook.trigger_event.assert_not_called()
    ex._get_context_usage_info.assert_not_called()
    active.add("PostToolUse")
    assert ex.execute("sample", {"key": "ok"}).success
    assert hook.trigger_event.call_args.kwargs["current_message"] == "latest"
    assert hook.trigger_event.call_args.kwargs["context"]["token_count"] == 13
    active.add("PreToolUse")
    assert ex.execute("sample", {"key": "ok"}).success
    assert [c.args[0] for c in hook.trigger_event.call_args_list] == ["PostToolUse", "PreToolUse", "PostToolUse"]


def test_parallel_failure_and_forwarded_denial_keep_original_order(monkeypatch):
    register()
    register("forward", metadata={"resolve_call": lambda args: ("hidden", args)})
    register("hidden")
    ex = _new_executor()
    monkeypatch.setattr(ex, "_denied_tools_for_call", lambda *args: {"hidden"})
    worker = OpenAIChatWorker([], [], {}, tool_executor=ex, permission_check_callback=lambda *_: "allow")
    original = worker._execute_one_tool_parallel

    def execute(name, call_id, *rest):
        if call_id == "3":
            raise RuntimeError("thread failure")
        return original(name, call_id, *rest)

    monkeypatch.setattr(worker, "_execute_one_tool_parallel", execute)
    calls = [call(1, {"key": "ok"}), call(2, {}, "forward"), call(3, {"key": "unknown"}), call(4, {})]
    worker._current_tool_calls = {c["id"]: c for c in calls}
    rows = worker._execute_all_tools()
    assert [r["tool_call_id"] for r in rows] == ["1", "2", "3", "4"]
    assert [r["success"] for r in rows] == [True, False, False, False]
    assert rows[1]["name"] == "hidden" and "未知" in rows[2]["content"]


def test_nested_filter_substitution_cannot_grant_access():
    from plugins.tool_runtime.execution.nested_calls import NestedCalls

    register()
    register("other")
    reg = ToolRegistry.get_instance()
    reg.register_schema_filter("test", lambda schemas, ctx: [reg.get("other").schema])
    parent = SimpleNamespace(metadata={"nested_tools": {}, "nested_mode": "session"}, name="batch")
    worker = SimpleNamespace(tools=[reg.get("sample").schema], session_id="s", tool_executor=_new_executor())
    with pytest.raises(PermissionError):
        NestedCalls(worker, "parent", parent).describe("sample")
