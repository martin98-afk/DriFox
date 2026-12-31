"""HTTP 分包、缓存统计与回复元数据使用同一份计数。"""

from unittest.mock import Mock

import httpx
import pytest

from plugins.model_backend.inference.cache_tracker import CacheHitRateTracker
from plugins.model_backend.inference.session import SessionModel
from tests.core.test_turn_transport import _sse, worker as worker


@pytest.mark.parametrize("mode", ["whole", "split", "cumulative"])
def test_usage_once(worker, monkeypatch, mode):
    """模拟一条 HTTP 流，只有用量字段的分包方式不同。"""
    cfg = {
        **worker.llm_config,
        "协议入口": "transport:openai_chat",
        "API_URL": "https://gateway.invalid/v1",
    }
    owner = Mock(
        _llm_config=cfg,
        _current_session_messages=[],
        session_id="",
        tool_resources=None,
        _interjections=None,
        _delivery_request_id="",
        options={},
        runtime_temporary=False,
        runtime_isolated=False,
        _session_events=None,
    )
    owner._cancelled.return_value = False
    model = SessionModel(owner)
    first = {
        "prompt_tokens": 120,
        "completion_tokens": 0,
        "total_tokens": 120,
        "prompt_tokens_details": {"cached_tokens": 100},
    }
    final = {"completion_tokens": 2, "total_tokens": 122}
    chunks = [
        {"choices": [{"index": 0, "delta": {"content": "ok"}}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
    ]
    if mode != "whole":
        chunks[0]["usage"] = first
    chunks.append({"choices": [], "usage": final if mode == "split" else {**first, **final}})
    requests = []

    def respond(_transport, request):
        requests.append(request)
        return _sse(*chunks)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", respond)
    try:
        model._make_api_call([{"role": "user", "content": "hi"}], use_cache=False)
        usage = model._last_usage
        agg = model._cache_tracker.get_session_stats()
        message = {
            "token_usage": {
                "input": usage["prompt_tokens"],
                "output": usage["completion_tokens"],
            }
        }
        model.attach_response_metadata(message)
        saved = message["token_usage"]
        assert (
            len(requests),
            agg.requests,
            agg.prompt_tokens,
            usage.get("cache_read"),
            saved.get("cache_read"),
            saved.get("cache_reported"),
        ) == (1, 1, 120, 100, 100, True)
    finally:
        model.close_transport()
        model._close_http_client()


@pytest.mark.parametrize("reported", [False, True])
def test_interrupted_usage_and_next_request(reported):
    tracker = CacheHitRateTracker()
    with pytest.raises(OSError):
        with tracker.stream_usage() as send:
            first = {"prompt_tokens": 12}
            if reported:
                first["prompt_tokens_details"] = {"cached_tokens": 0}
            send(first)
            send({"completion_tokens": 2})
            raise OSError("断流")
    assert tracker.get_last_stats().cache_reported is reported
    with tracker.stream_usage() as send:
        send({"prompt_tokens": 18, "prompt_tokens_details": {"cached_tokens": 7}})
        send({"prompt_tokens": 18, "completion_tokens": 4})
    stats = tracker.get_session_stats()
    assert (stats.requests, stats.prompt_tokens, stats.completion_tokens) == (2, 30, 6)
    assert (stats.cache_hits, stats.cache_misses, stats.cache_unknown) == (1, int(reported), int(not reported))
    with tracker.stream_usage():
        pass
    assert stats.requests == 2
