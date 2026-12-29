"""读入后释放原始记录，测量规范化会话自身保留的 Python 内存。"""

import gc
import tracemalloc
from statistics import median
from time import perf_counter_ns

import orjson
import pytest

from plugins.conversation_engine.core.conversation.chat_session import ChatSession


@pytest.mark.perf
def test_history_metadata_residency():
    messages = []
    for i in range(2000):
        messages.append({"role": "user", "content": f"提问 {i}", "_turn_id": f"id-{i}", "params": {}})
        messages.append(
            {
                "role": "assistant",
                "content": f"回复 {i}。",
                "_output_phase": "final",
                "elapsed_ms": 500,
                "ttft_ms": 97,
                "model_name": f"model-example-{i % 3}",
                "provider_name": "model-provider",
                "config_id": "demo-agent-chat",
                "round_id": str(i),
                "token_usage": {"total_tokens": 25 + i},
            }
        )
    payload = orjson.dumps(messages)
    del messages
    elapsed = []
    for _ in range(12):
        data = orjson.loads(payload)
        start = perf_counter_ns()
        session = ChatSession(messages=data)
        elapsed.append((perf_counter_ns() - start) / 1e6)
        del session, data
    gc.collect()
    owns_trace = not tracemalloc.is_tracing()
    if owns_trace:
        tracemalloc.start()
    try:
        start_bytes = tracemalloc.get_traced_memory()[0]
        session = ChatSession(messages=orjson.loads(payload))
        gc.collect()
        retained = tracemalloc.get_traced_memory()[0] - start_bytes
    finally:
        if owns_trace:
            tracemalloc.stop()
    assert len(session.messages) == 4000
    assert session.messages[-1]["token_usage"] == {"total_tokens": 2024}
    roles = len({id(m["role"]) for m in session.messages})
    phases = len({id(m["_output_phase"]) for m in session.messages if "_output_phase" in m})
    print(f"metadata normalize={median(elapsed[2:]):.3f}ms retained={retained} roles={roles} phases={phases}")
