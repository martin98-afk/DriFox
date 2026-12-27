"""流式状态映射必须实时反映 worker 的变化，包含运行中取消和重试。"""

from types import SimpleNamespace

import pytest

from plugins.conversation_engine.core.workers.stream_sink_context import StreamSinkContext


def test_stream_context_reads_current_worker_state():
    worker = SimpleNamespace(_is_cancelled=False, _response_chunks=[], _reasoning_content="思考", _custom=0)
    ctx = StreamSinkContext(worker)
    ctx.bind(response="first")
    assert ctx.response == "first" and not ctx.is_cancelled
    assert ctx.response_chunks is worker._response_chunks
    worker._is_cancelled = True
    worker._response_chunks = ["重试"]
    assert ctx.is_cancelled and ctx.response_chunks is worker._response_chunks
    ctx.chunks_total_len = 2
    ctx.custom = 7
    assert worker._chunks_total_len == 2 and worker._custom == 7
    assert ctx.reasoning_content == "思考"
    ctx.reasoning_content = "当前"
    ctx.bind(response="next", stream=False)
    assert ctx.reasoning_content == "当前" and worker._reasoning_content == "思考"
    assert ctx.response == "next" and not ctx.stream
    with pytest.raises(AttributeError):
        getattr(ctx, "missing")
    with pytest.raises(AttributeError):
        getattr(StreamSinkContext.__new__(StreamSinkContext), "is_cancelled")


def test_stream_context_supports_worker_without_dict():
    class Worker:
        __slots__ = ("_is_cancelled",)

    worker = Worker()
    ctx = StreamSinkContext(worker)
    ctx.is_cancelled = True
    assert worker._is_cancelled is ctx.is_cancelled is True
