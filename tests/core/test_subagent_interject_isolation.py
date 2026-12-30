"""子任务先完成工具时，主会话仍须收到插话。"""

import queue
import threading
from types import SimpleNamespace as NS
from unittest.mock import Mock

from plugins.foundation.infra.dispatch import Worker

from plugins.tool_backend.execution.resources import ToolResources
from plugins.model_backend.inference.model_exchange import ModelExchange
from plugins.runtime_bridge.execution.delegation import SubAgentExecutor
from plugins.tool_backend.toolkit import ToolResult


def test_child_finishes_tool_before_parent_consumes_interjection(monkeypatch):
    backend = NS(_hook_message_queue=queue.Queue(), _pre_tool_message_queue=queue.Queue())
    backend._hook_message_queue.put({"role": "user", "content": "改看这个问题", "_interject": True})
    pre = {"role": "user", "content": "父任务工具提示", "_hook_event": "PreToolUse"}
    backend._pre_tool_message_queue.put(pre)
    executor = NS(_backend=backend, bind=lambda *a, **kw: lambda args: ToolResult(True, content="完成"))
    child = SubAgentExecutor(
        task_id="child",
        agent_name="build",
        task_description="测试",
        llm_config={},
        agent_manager=None,
        tool_resources=executor,
    )
    monkeypatch.setattr(child, "_check_ui_tool_permission", lambda *a: "allow")
    monkeypatch.setattr(child, "_serialize_for_api", lambda msgs: NS(messages=msgs))
    row = child._call_child_tool({"id": "c1", "function": {"name": "read", "arguments": {}}})
    assert row["success"]
    assert backend._pre_tool_message_queue.get_nowait() == pre

    parent = ModelExchange.__new__(ModelExchange)
    Worker.__init__(parent)
    parent.tool_resources = executor
    parent.session_id = "parent"
    parent._live_messages = []
    parent._append_to_api_cache = Mock()
    parent._trigger_interject_user_hooks = lambda m: [m]
    parent._emit_with_callback = Mock()
    session = []
    for _ in range(2):
        parent._inject_pending_hook_messages(session, include_team_mail=False)
    assert session == parent._live_messages == [{"role": "user", "content": "改看这个问题"}]
    parent._append_to_api_cache.assert_called_once_with(session)
    assert [(c.args[0], c.args[2]) for c in parent._emit_with_callback.call_args_list] == [("queued_user_injected", 1)]


def test_tool_hooks_delivered_to_caller_and_replace_does_not_drain_parent(monkeypatch):
    def hook(text):
        return NS(output=text, success=True, decision="continue", status_message="", add_to_context=True)

    replace = '{"hookSpecificOutput":{"hookEventName":"PostToolUse","replaceContent":"处理后的结果"}}'
    hm = Mock()
    hm.trigger_event.side_effect = lambda event, **kw: (
        [hook("调用前")] if event == "PreToolUse" else [hook(replace), hook("调用后")]
    )
    backend = NS(
        hook_manager=hm,
        session_manager=None,
        _hook_message_queue=queue.Queue(),
        _pre_tool_message_queue=queue.Queue(),
        _hook_messages_updated=Mock(),
    )
    pending = {"role": "user", "_interject": True, "content": "留给主会话"}
    backend._hook_message_queue.put(pending)
    te = ToolResources.__new__(ToolResources)
    te._backend, te._workdir, te._lock = backend, "", threading.Lock()
    te._session_id, te._call_id = "parent", "c1"
    te._builtin_tools = NS(
        mcp_manager=NS(is_connected=True, call_tool_sync=lambda *a: ToolResult(True, content="原始结果"))
    )
    for name, value in [
        ("is_valid", True),
        ("_try_recover_mcp_prefix", None),
        ("_get_required_args", []),
        ("_record_file_operation_before", None),
        ("_check_team_member", False),
    ]:
        monkeypatch.setattr(te, name, Mock(return_value=value))
    child = []
    from plugins.hook_dispatch.tool_hooks import ToolHooks

    hooks = ToolHooks(te)
    hooks._get_context_usage_info = lambda sid: (0, 0)
    context = {"current_role": "subagent", "is_subagent_call": True}
    name = "mcp__test__read"
    hooks.runtime_hook("PreToolUse", name, {}, "parent", {}, child, context=context)
    result = te.bind(name, context=context)({})
    answer = hooks.runtime_hook(
        "PostToolUse", name, {}, "parent", {"ok": True, "content": result.content}, child, context=context
    )
    assert answer["content"] == "处理后的结果"
    assert [m["_hook_event"] for m in child] == ["PreToolUse", "PostToolUse"]
    assert "调用前" in child[0]["content"] and "调用后" in child[1]["content"]
    assert all(c.kwargs["skip_finished_callback"] for c in hm.trigger_event.call_args_list)
    assert backend._hook_message_queue.get_nowait() is pending
    assert backend._hook_message_queue.empty() and backend._pre_tool_message_queue.empty()


def test_foreign_session_interject_not_consumed_by_other_worker():
    """共享 hook 队列：插话带 _delivery_session_id 时别的会话 worker 不得消费。"""
    backend = NS(_hook_message_queue=queue.Queue(), _pre_tool_message_queue=queue.Queue())
    foreign = {"role": "user", "content": "给别的会话", "_interject": True, "_delivery_session_id": "other"}
    backend._hook_message_queue.put(foreign)
    executor = NS(_backend=backend)
    parent = ModelExchange.__new__(ModelExchange)
    Worker.__init__(parent)
    parent.tool_resources = executor
    parent.session_id = "parent"
    parent._live_messages = []
    parent._append_to_api_cache = Mock()
    parent._trigger_interject_user_hooks = lambda m: [m]
    parent._emit_with_callback = Mock()
    session = []
    parent._inject_pending_hook_messages(session, include_team_mail=False)
    assert session == []
    assert backend._hook_message_queue.get_nowait() is foreign


def test_own_session_interject_consumed_and_delivery_key_stripped():
    """本会话插话正常消费；_delivery_session_id 传输键不落入消息。"""
    backend = NS(_hook_message_queue=queue.Queue(), _pre_tool_message_queue=queue.Queue())
    mine = {"role": "user", "content": "我的插话", "_interject": True, "_delivery_session_id": "parent"}
    backend._hook_message_queue.put(mine)
    executor = NS(_backend=backend)
    parent = ModelExchange.__new__(ModelExchange)
    Worker.__init__(parent)
    parent.tool_resources = executor
    parent.session_id = "parent"
    parent._live_messages = []
    parent._append_to_api_cache = Mock()
    parent._trigger_interject_user_hooks = lambda m: [m]
    parent._emit_with_callback = Mock()
    session = []
    parent._inject_pending_hook_messages(session, include_team_mail=False)
    assert [m["content"] for m in session] == ["我的插话"]
    assert all("_delivery_session_id" not in m for m in session)
