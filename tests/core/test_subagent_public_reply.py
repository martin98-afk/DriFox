"""子代理的独立思考记录和发给父会话的正文不能混用。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.conversation_engine.core.conversation.message_content import (
    group_messages_for_display,
    normalize_message,
)
from plugins.conversation_engine.core.conversation.subagent_quote import public_delivery
from plugins.conversation_engine.core.workers.subagent_worker import SubAgentExecutor


@pytest.mark.parametrize("end_tool", [False, True])
def test_child_reasoning_stays_in_its_log_and_checkpoint(monkeypatch, end_tool):
    manager = Mock()
    manager.get_agent.return_value = SimpleNamespace(inherit_history=False)
    manager.get_agent_system_prompt.return_value = "检查目录"
    manager.get_agent_tools_schema.return_value = [{"function": {"name": "finish"}}] if end_tool else []
    worker = SubAgentExecutor("turn", "build", "复核", {}, agent_manager=manager)
    store = worker.thread_store = Mock()
    store.pending.return_value = ([], 0)
    store.finish_if_drained.return_value = True
    calls = [{"id": "end", "type": "function", "function": {"name": "finish", "arguments": "{}"}}] if end_tool else []

    def finish_tool(_calls):
        worker._end_turn_requested = True
        return [{"role": "tool", "tool_call_id": "end", "content": "ok"}], []

    monkeypatch.setattr(worker, "_make_api_call", lambda *_: ("核对完成", calls, "测试专用思考"))
    monkeypatch.setattr(worker, "_execute_tools", finish_tool)
    finished = []
    worker.finished_with_result.connect(lambda _, text: finished.append(text))
    worker.run()
    assert not worker.execution_error
    assert finished == ["核对完成"]
    assert worker.last_result == worker.get_summary()["result"] == "核对完成"
    store.finish_if_drained.assert_called_once_with("turn", "核对完成")
    checkpoint = store.checkpoint.call_args.args[1]
    reply = next(m for m in reversed(checkpoint) if m["role"] == "assistant")
    assert reply["content"] == "核对完成" and reply["reasoning_content"] == "测试专用思考"
    assert [log["content"] for log in worker.get_logs() if log["type"] == "thinking"] == ["测试专用思考"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("<think>推理一</think>\n\n结果", "结果"),
        ("<THINK>一</THINK><think>二</think>结果", "结果"),
        ("结果<think>被截断", "结果"),
        ("<think>只有思考", ""),
        ("<think>日志中有未闭合的 ` </think>结果", "结果"),
        ("<think>一<think>二</think>三</think>结果", "结果"),
        ("说明 `<think>示例</think>`", "说明 `<think>示例</think>`"),
        ("```xml\n<think>示例</think>\n```", "```xml\n<think>示例</think>\n```"),
    ],
)
def test_tagged_stream_is_cleaned_after_reassembly(text, expected):
    worker = SubAgentExecutor("turn", "build", "检查", {}, agent_manager=None)
    parts = [SimpleNamespace(type="content_delta", text=char) for char in text]
    assert worker._aggregate_events(parts)[0] == expected


@pytest.mark.parametrize("legacy", ["text", "envelope", "clean"])
def test_replayed_mail_has_the_same_public_answer_as_live_delivery(legacy):
    body = "<think>测试专用思考</think>\n\n核对完成"
    mail = {
        "role": "user",
        "_hook_event": "SubAgentFinished",
        "_hook_injected": True,
        "_delivery_id": "final-1",
        "content": f"子代理任务完成: ✅ [build] 复核 (id: t1)\n执行结果：\n{body}",
    }
    if legacy != "text":
        mail["_subagent_mail"] = {"kind": "final", "label": "build", "body": body, "turn_id": "t1"}
    if legacy == "clean":
        mail["_subagent_mail"]["body"] = "核对完成"
    for message in (mail, normalize_message(mail)):
        assert public_delivery(message)["mail"]["body"] == "核对完成"
        projected = group_messages_for_display([message], consolidated=True)[0][0]
        assert projected["_quote_meta"]["body"] == "核对完成"
        assert projected["_quote_delivery_id"] == "final-1"
    assert "测试专用思考" not in str(normalize_message(mail))
    assert body in mail["content"]
    assert normalize_message({"role": "user", "content": body})["content"] == body
