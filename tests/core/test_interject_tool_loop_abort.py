"""用户插话到达后，待执行工具调用应被配对取消。"""

from tests.runtime_probe import drive, model_probe


def test_interject_skips_pending_tool_calls_with_protocol_results():
    tools = [{"function": {"name": n}} for n in ("read", "grep")]
    model = model_probe([{"role": "user", "content": "test"}], [], {}, tools)
    owner = model._owner
    invoked = []
    owner._invoke = lambda *args: invoked.append(args)
    emitted = []
    owner.tool_result_received.connect(lambda *args: emitted.append(args), mode="direct")
    model._has_pending_interject = lambda: True

    def reply(messages, **kwargs):
        if model._owner._loop_round_count == 1:
            for i, tool in enumerate(tools, 1):
                cid = f"call-{i}"
                model._current_tool_calls[cid] = dict(id=cid, function=dict(**tool["function"], arguments="{}"))
            return True, False
        model._response_chunks.append("ok")
        return False, False

    model._make_api_call = reply
    drive(model)
    results = list(owner.tool_messages.values())
    assert not invoked
    assert [r["tool_call_id"] for r in results] == ["call-1", "call-2"]
    assert all(not r["success"] and "插话" in r["content"] for r in results)
    assert len(emitted) == 2 and all(not args[-1].success for args in emitted)
