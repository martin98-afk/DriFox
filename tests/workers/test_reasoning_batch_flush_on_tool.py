"""通过真实 Responses 传输器和批处理接收器检查思考与下一事件的先后次序。"""

from importlib import import_module

import pytest

from plugins.conversation_engine.core.workers.chat_worker import OpenAIChatWorker


@pytest.mark.parametrize("boundary", ["tool_call_begin", "tool_args_delta", "tool_call_done", "content_delta"])
def test_reasoning_batch_flushed_before_next_event(qapp, boundary):
    """同步生成器只在前一条事件已被消费后才继续，不依赖 sleep 或机器快慢。"""
    transport = import_module("plugins.system-transports.transports.openai_responses").OpenAIResponsesTransport()
    sink = import_module("plugins.system-stream-sinks.stream_sinks.openai_chat").OpenAIChatStreamSink()
    worker = OpenAIChatWorker(messages=[], session_messages=[], llm_config={"模型名称": "gpt-6.2-sol"})
    worker._guarded_stream_iter = iter
    worker._get_stream_sink = lambda _: sink
    signals = []
    worker._emit_with_callback = lambda name, sig, *args: signals.append((name, args))
    item = {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "read", "arguments": "{}"}
    begin = {"type": "response.output_item.added", "item": item}
    args = {"type": "response.function_call_arguments.delta", "item_id": "fc_1", "delta": "{}"}
    done = {"type": "response.output_item.done", "item": item}
    content = {"type": "response.output_text.delta", "delta": "正文" * 100}
    expected = "A" * 22 + "\n\n**核对**"

    def received():
        return "".join(a[0] for name, a in signals if name == "reasoning_content_received")

    def stream():
        yield {"type": "response.reasoning_summary_text.delta", "summary_index": 0, "delta": "A" * 22}
        yield {"type": "response.reasoning_summary_text.delta", "summary_index": 1, "delta": "**核对**"}
        yield {"tool_call_begin": begin, "tool_args_delta": args, "tool_call_done": done, "content_delta": content}[
            boundary
        ]
        # 此时远端还未发送结束事件，思考末包必须已在 UI 信号队列中。
        assert received() == expected
        if boundary == "tool_call_begin":
            yield args
            yield done
        elif boundary != "content_delta":
            yield content
        yield {"type": "response.completed", "response": {}}

    worker._consume_stream_via_sink(transport.to_events(stream()), transport)
    assert received() == expected == worker._get_reasoning_content()
    names = [name for name, _ in signals]
    assert names.count("thinking_started") == 1
    last_reasoning = max(i for i, name in enumerate(names) if name == "reasoning_content_received")
    assert all(i > last_reasoning for i, name in enumerate(names) if name in ("tool_call_started", "content_received"))
