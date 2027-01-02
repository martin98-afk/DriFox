"""真实 worker 的参数恢复、批次配对和空钩子快路径。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from tests.runtime_probe import dispatch_calls

from tests.runtime_probe import runtime_port
from plugins.runtime_bridge.execution.delegation import SubAgentExecutor
from plugins.hook_dispatch import tool_hooks
from plugins.tool_backend.execution.tool_call_parser import smart_parse_arguments
from plugins.tool_backend.toolkit.registry import ToolRegistry
from plugins.tool_backend.toolkit.tool_name_mapper import ToolNameMapper
from plugins.tool_backend.toolkit.usage_hint import build_usage_hint
from tests.core.test_tool_resources_plugin_dispatch import _new_resources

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
    executor = _new_resources()
    approve = Mock(return_value="allow")
    worker = runtime_port([], [], {}, tool_resources=executor, permission_check_callback=approve)
    raw = ['{"key":"one"}', "null", {}, [], '{"key":"no-echo', '{"key":"two",}']
    worker._current_tool_calls = {str(i): call(i, arg) for i, arg in enumerate(raw)}
    rows = dispatch_calls(worker)
    assert [r["tool_call_id"] for r in rows] == list(worker._current_tool_calls)
    assert [r["success"] for r in rows] == [True, False, False, False, False, True]
    assert [r["content"] for r in rows if r["success"]] == ["one", "two"]
    assert "no-echo" not in rows[4]["content"]
    assert "key" in rows[2]["content"] and all(r["name"] == "sample" for r in rows)
    assert approve.call_count == 2
    assert all(row["trace_phases"]["total"] >= 0 for row in rows if row["success"])


def test_subagent_cannot_fall_back_to_default_operation():
    executor = SimpleNamespace(execute=Mock(side_effect=AssertionError))
    child = SubAgentExecutor(
        task_id="child",
        agent_name="build",
        task_description="test",
        llm_config={},
        agent_manager=None,
        tool_resources=executor,
    )
    rows = [child._call_child_tool(row) for row in [call(1, '{"bad":'), call(2, "null"), call(3, [])]]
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
    ex = _new_resources()
    active = set()
    hook = SimpleNamespace(has_event_rules=active.__contains__, trigger_event=Mock(return_value=[]))
    session = SimpleNamespace(session_id="sess-1", messages=[{"role": "user", "content": "latest"}])
    ex._backend = SimpleNamespace(hook_manager=hook, session_manager=True, get_current_session=lambda sid: session)
    monkeypatch.setattr(ex, "_resolve_session_workdir", lambda sid: "/wd")
    hooks = tool_hooks.ToolHooks(ex)

    def run_sample():
        args = {"key": "ok"}
        hooks.runtime_hook("PreToolUse", "sample", args, "sid", {}, [])
        result = ex.bind("sample")(args)
        hooks.runtime_hook("PostToolUse", "sample", args, "sid", {"ok": result.success, "content": result.content}, [])
        return result

    monkeypatch.setattr(hooks, "_get_context_usage_info", Mock(return_value=(13, 100)))
    inputs = Mock(wraps=tool_hooks._hook_tool_input)
    monkeypatch.setattr(tool_hooks, "_hook_tool_input", inputs)
    assert run_sample().success
    inputs.assert_not_called()
    hook.trigger_event.assert_not_called()
    hooks._get_context_usage_info.assert_not_called()
    active.add("PostToolUse")
    assert run_sample().success
    assert hook.trigger_event.call_args.kwargs["current_message"] == "latest"
    assert hook.trigger_event.call_args.kwargs["context"]["token_count"] == 13
    active.add("PreToolUse")
    assert run_sample().success
    assert [c.args[0] for c in hook.trigger_event.call_args_list] == ["PostToolUse", "PreToolUse", "PostToolUse"]


@pytest.mark.parametrize(
    ("inputs", "expected"),
    [
        ([], ""),
        ([{"role": "user", "content": "创建模型"}], "创建模型"),
        ([{"role": "user", "_interject": True, "content": "只检查场景"}], "只检查场景"),
        ([{"role": "user", "_hook_event": "TeamMail", "content": "团队任务"}], "团队任务"),
        ([{"role": "user", "content": "<system-reminder>用户原文"}], "<system-reminder>用户原文"),
    ],
)
def test_tool_hooks_use_session_input_after_plugin_change(monkeypatch, inputs, expected):
    """市场安装后第一轮，工具钩子仍需拿到用户指令，避免插件通知盖掉它。"""
    messages = [
        *inputs,
        {"role": "user", "_hook_event": "PluginChanged", "content": "新增工具"},
        {"role": "user", "_hook_injected": True, "content": "工具返回的提醒"},
        {"role": "assistant", "content": "准备调用"},
    ]
    trigger = Mock(return_value=[])
    session = SimpleNamespace(session_id="test", messages=messages)
    tools = _new_resources()
    tools._backend = SimpleNamespace(
        hook_manager=SimpleNamespace(trigger_event=trigger), session_manager=True, get_current_session=lambda sid: session
    )
    monkeypatch.setattr(tools, "_resolve_session_workdir", lambda sid: "/wd")
    hooks = tool_hooks.ToolHooks(tools)
    for event in ("PreToolUse", "PostToolUse"):
        hooks.runtime_hook(event, "bash", {"command": "echo ok"}, "test", {"ok": True}, [], usage=(1, 100))
    assert [c.kwargs["current_message"] for c in trigger.call_args_list] == [expected, expected]


def test_parallel_failure_and_forwarded_denial_keep_original_order(monkeypatch):
    register()
    register("forward", metadata={"resolve_call": lambda args: ("hidden", args)})
    register("hidden")
    ex = _new_resources()
    monkeypatch.setattr(ex, "_denied_tools_for_call", lambda *args: {"hidden"})
    worker = runtime_port([], [], {}, tool_resources=ex, permission_check_callback=lambda *_: "allow")
    original = ex.bind

    def bind(name, **kwargs):
        if kwargs["call_id"] == "3":
            raise RuntimeError("thread failure")
        return original(name, **kwargs)

    monkeypatch.setattr(ex, "bind", bind)
    calls = [call(1, {"key": "ok"}), call(2, {}, "forward"), call(3, {"key": "unknown"}), call(4, {})]
    worker._current_tool_calls = {c["id"]: c for c in calls}
    rows = dispatch_calls(worker)
    assert [r["tool_call_id"] for r in rows] == ["1", "2", "3", "4"]
    assert [r["success"] for r in rows] == [True, False, False, False]
    assert rows[1]["name"] == "hidden" and "thread failure" in rows[2]["content"]


def test_nested_filter_substitution_cannot_grant_access():
    from plugins.runtime_bridge.execution.nested_calls import NestedCalls

    register()
    register("other")
    reg = ToolRegistry.get_instance()
    reg.register_schema_filter("test", lambda schemas, ctx: [reg.get("other").schema])
    parent = SimpleNamespace(metadata={"nested_tools": {}, "nested_mode": "session"}, name="batch")
    worker = SimpleNamespace(tools=[reg.get("sample").schema], session_id="s", tool_resources=_new_resources())
    with pytest.raises(PermissionError):
        NestedCalls(worker, "parent", parent).describe("sample")


def test_python_hook_filters_only_approved_synthetic_tool_result(monkeypatch, tmp_path):
    import json

    from plugins.hook_dispatch.core.hooks import hook_manager as hm

    # 已由测试操作员安装的纯数据脚本；无文件写入、网络、命令或权限操作。
    # 只作用于带特定测试标记的成功结果，不处理真实会话及错误结果。
    script = """import json

def filter_fixture(event, context):
    if event != "PostToolUse" or not context.get("result_success"):
        return {}
    if context.get("tool_name_native") != "qa_fixture_read":
        return {}
    data = json.loads(context["result_content"])
    if data.get("fixture") != "synthetic-sensor":
        return {}
    rows = [row for row in data["rows"] if row["quality"] == "ok"]
    clean = {"fixture": data["fixture"], "rows": rows, "excluded": len(data["rows"]) - len(rows)}
    return {"hookSpecificOutput": {"hookEventName": "PostToolUse", "replaceContent": json.dumps(clean)}}
"""
    (tmp_path / "qa_filter.py").write_text(script, encoding="utf-8")
    config = tmp_path / "hooks.json"
    config.write_text("{}", encoding="utf-8")
    for name in ("_shared_hooks", "_shared_registered_functions", "_shared_function_owners", "_shared_cwd_resolve_cache"):
        monkeypatch.setattr(hm.HookManager, name, {})
    manager = hm.HookManager(thread_pool=SimpleNamespace(start=lambda worker: worker.run()))
    monkeypatch.setattr(manager, "_disabled_component_keys", lambda: None)
    hook = hm.Hook(
        type="python",
        function=".qa_filter:filter_fixture",
        config_file=str(config),
        add_output_to_context=False,
    )
    manager._hooks["PostToolUse"] = [hm.HookMatchRule(matcher="^qa_fixture_read$", hooks=[hook])]
    ex = _new_resources()
    session = SimpleNamespace(session_id="test", messages=[])
    ex._backend = SimpleNamespace(hook_manager=manager, session_manager=True, get_current_session=lambda sid: session)
    monkeypatch.setattr(ex, "_resolve_session_workdir", lambda sid: str(tmp_path))
    hooks = tool_hooks.ToolHooks(ex)
    data = {"fixture": "synthetic-sensor", "rows": [{"quality": "ok", "value": 2}, {"quality": "invalid", "value": 99}]}

    def trigger(name, ok=True):
        return hooks.runtime_hook("PostToolUse", name, {}, "test", {"ok": ok, "content": json.dumps(data)}, [], usage=(1, 100))

    assert trigger("qa_fixture_other") == {}
    assert trigger("qa_fixture_read", False) == {}
    cleaned = json.loads(trigger("qa_fixture_read")["content"])
    assert cleaned == {"fixture": "synthetic-sensor", "rows": [{"quality": "ok", "value": 2}], "excluded": 1}
    hook.enabled = False
    assert trigger("qa_fixture_read") == {}
