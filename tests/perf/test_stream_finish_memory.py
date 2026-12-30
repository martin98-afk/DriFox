"""对长推理的结束检查单独采样，排除模型返回正文和推理块的分配。"""

import tracemalloc

import pytest

from tests.plugins.test_stream_sink_content_batch import _Ctx, _load


@pytest.mark.perf
@pytest.mark.parametrize("with_body", [False, True])
def test_finish_does_not_duplicate_reasoning(with_body):
    mod = _load()
    ctx = _Ctx()
    ctx.reasoning_chunks = [""] + ["推理🦊" * 1024] * 2048
    events = [mod.StreamEvent(type="finish", finish_reason="stop")]
    if with_body:
        events.insert(0, mod.StreamEvent(type="content_delta", text="正文"))
    sink = mod.OpenAIChatStreamSink()
    if tracemalloc.is_tracing():
        pytest.skip("已有全局内存采样，避免重置调用者的峰值")
    tracemalloc.start()
    try:
        assert sink.consume(events, ctx) == (False, False)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    print(f"with_body={with_body} finish_peak={peak} B")
    assert peak < 1024 * 1024
