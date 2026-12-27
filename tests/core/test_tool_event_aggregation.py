"""工具事件批内复用，批间重新查询。"""

from plugins.conversation_engine.contracts.stream_sink import StreamEvent
from plugins.conversation_engine.core.hooks.hook_manager import Hook, HookManager, HookMatchRule, HookType
from plugins.conversation_engine.core.workers.subagent_worker import SubAgentExecutor
from plugins.tool_runtime import toolkit
from plugins.tool_runtime.toolkit.registry import ToolRegistry
from plugins.tool_runtime.toolkit.tool_name_mapper import ToolNameMapper


def test_tool_hooks_share_only_one_event_snapshot(monkeypatch):
    registry = ToolRegistry()
    monkeypatch.setattr(ToolRegistry, "_instance", registry)
    monkeypatch.setattr(ToolNameMapper, "_alias_snapshot", None)
    reads = []
    monkeypatch.setattr(toolkit, "_ensure_plugin_tools_loaded", lambda: reads.append(True))
    manager = HookManager.__new__(HookManager)
    monkeypatch.setattr(manager, "_disabled_component_keys", lambda: frozenset({"p:hooks:disabled"}))
    monkeypatch.setattr(manager, "_execute_hook", lambda hook, context, **kwargs: hook.id)

    def rule(name, matcher):
        hook = Hook(id=name, type=HookType.PROMPT.value, prompt=name)
        return HookMatchRule(matcher=matcher, hooks=[hook], skill_name="p")

    manager._hooks = {
        "PreToolUse": [
            rule("one", "tool:fetch"),
            rule("disabled", "tool:fetch"),
            rule("two", "tool:inspect"),
            rule("regex", "^FETCH$"),
        ]
    }
    context = {"tool_name": "Fetch"}
    schema = {"type": "function", "function": {"name": "inspect", "parameters": {"type": "object"}}}
    assert registry.register("inspect", schema, aliases=["Fetch"], source="plugin:p", danger="safe")
    assert manager.trigger_event("PreToolUse", context) == ["one", "two", "regex"]
    assert len(reads) == 1
    assert context.keys() == {"tool_name", "message", "event_name", "timestamp"}
    assert registry.unregister("inspect")
    assert manager.trigger_event("PreToolUse", context) == ["regex"]
    assert len(reads) == 2
    assert manager.trigger_event("PreToolUse", context, only_matchers={"^FETCH$"}) == ["regex"]
    assert len(reads) == 2


def test_interleaved_args_keep_call_order_done_replacement_and_index_fallback():
    worker = SubAgentExecutor("test", "explore", "inspect", {}, agent_manager=None)
    events = [
        StreamEvent("tool_args_delta", tool_call_id="a", text="旧值"),
        StreamEvent("tool_call_begin", tool_call_id="b", index=2, name="read"),
        StreamEvent("tool_args_delta", index=2, text='{"path":"'),
        StreamEvent("tool_call_done", tool_call_id="a", name="write", arguments='{"内容":"🦊"}'),
        StreamEvent("tool_args_delta", tool_call_id="a", text=" "),
        StreamEvent("tool_args_delta", index=2, text='文件"}'),
        StreamEvent("tool_call_done", index=2),
        StreamEvent("tool_args_delta", tool_call_id="no_name", text="unused"),
        StreamEvent("tool_call_begin", name="list"),
    ]
    _, calls, _ = worker._aggregate_events(events)
    assert [(item["id"], item["function"]) for item in calls] == [
        ("a", {"name": "write", "arguments": '{"内容":"🦊"} '}),
        ("b", {"name": "read", "arguments": '{"path":"文件"}'}),
        ("subagent_3", {"name": "list", "arguments": "{}"}),
    ]
