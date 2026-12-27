"""回归测试：用户插话到达后，待执行工具调用应被配对取消。"""

from plugins.conversation_engine.core.workers.chat_worker import OpenAIChatWorker


def test_interject_skips_pending_tool_calls_with_protocol_results():
    worker = OpenAIChatWorker.__new__(OpenAIChatWorker)
    worker._current_tool_calls = {
        "call-1": {
            "id": "call-1",
            "function": {"name": "read", "arguments": '{"path":"a.py"}'},
        },
        "call-2": {
            "id": "call-2",
            "function": {"name": "grep", "arguments": '{"pattern":"TODO"}'},
        },
    }
    worker.tool_result_received = object()
    emitted = []
    worker._emit_with_callback = lambda event, signal, *args: emitted.append((event, args))

    results = worker._skip_tool_calls_for_interject()

    assert [result["tool_call_id"] for result in results] == ["call-1", "call-2"]
    assert all(result["success"] is False for result in results)
    assert all("插话" in result["content"] for result in results)
    assert [event for event, _ in emitted] == ["tool_result_received", "tool_result_received"]
    assert all(args[-1].success is False for _, args in emitted)
