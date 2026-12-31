"""流式状态映射必须实时反映 worker 的变化，包含运行中取消和重试。"""

from types import SimpleNamespace

import pytest

from plugins.model_backend.inference.stream_sink_context import StreamSinkContext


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


def test_stream_usage_retains_split_counters_and_ignores_zero_placeholders():
    import time
    from unittest.mock import Mock

    from plugins.model_backend.inference.session import SessionModel

    model = SessionModel.__new__(SessionModel)
    model._prices = {}
    model._last_usage = None
    model._owner = Mock()
    model._llm_req_t0 = time.monotonic() - 1
    model._last_ttft_ms = 100
    ctx = StreamSinkContext(model)
    ctx.last_usage = {"prompt_tokens": 1234, "completion_tokens": 0}
    ctx.last_usage = {"prompt_tokens": 0, "completion_tokens": 20}
    ctx.last_usage = {"prompt_tokens": 0, "completion_tokens": 0}
    assert ctx.last_usage == {"prompt_tokens": 1234, "completion_tokens": 20}
    assert model._owner.request_usage.call_count == 2
    assert model._owner.request_usage.call_args.args[0] == ctx.last_usage


def test_request_pricing_uses_cache_rates_and_preserves_explicit_zero():
    from plugins.model_backend.inference.cache_tracker import request_cost_usd

    usage = dict(prompt_tokens=1000, completion_tokens=100, cache_read=500, cache_write_5m=100)
    prices = dict(input=2, output=8, cache_read=0.25, cache_write=2.5)
    assert request_cost_usd(usage, prices) == pytest.approx((400 * 2 + 100 * 8 + 500 * 0.25 + 100 * 2.5) / 1e6)
    assert request_cost_usd(usage, {}) is None
    assert request_cost_usd(usage, dict.fromkeys(prices, 0)) == 0
    assert request_cost_usd(dict(usage, cache_read=1001), prices) is None
