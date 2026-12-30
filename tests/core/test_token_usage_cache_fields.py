# -*- coding: utf-8 -*-
"""T-010：token_usage 落库必须带缓存四键（双语义）。

事实前提（plugins/system-stream-sinks/stream_sinks/openai_chat.py:199-206、:571-578）：
`ctx.last_usage` 由 sink 归一成 3 字段（prompt_tokens/completion_tokens/total_tokens），
两种 provider 语义的差别不在 last_usage 形态，而在 CacheStats.input_includes_cache：
- OpenAI：prompt_tokens 已含 cached，未命中 = input - cache_read
- Anthropic：input_tokens 与缓存三段并列，未命中 = input + write5m + write1h
所以落库必须同时写 input_includes_cache，否则事后无法还原命中率。
"""

from __future__ import annotations

from plugins.conversation_engine.core.workers.cache_tracker import CacheHitRateTracker
from plugins.conversation_engine.core.workers.model_exchange import _build_token_usage

OPENAI_USAGE = {
    "prompt_tokens": 10_000,
    "completion_tokens": 200,
    "total_tokens": 10_200,
    "prompt_tokens_details": {"cached_tokens": 8_000},
}

ANTHROPIC_USAGE = {
    "input_tokens": 1_000,
    "output_tokens": 200,
    "cache_read_input_tokens": 8_000,
    "cache_creation_input_tokens": 500,
}

ANTHROPIC_NESTED = {
    "input_tokens": 1_000,
    "output_tokens": 200,
    "cache_read_input_tokens": 8_000,
    "cache_creation": {"ephemeral_5m_input_tokens": 300, "ephemeral_1h_input_tokens": 100},
}

def _normalized(input_tokens: int, output_tokens: int) -> dict:
    """sink 归一后的 last_usage 形态（两种 provider 相同）。"""
    return {
        "prompt_tokens": input_tokens,
        "completion_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
    }

def _tracked(provider_usage: dict, normalized: dict) -> dict:
    tracker = CacheHitRateTracker()
    stats = tracker.record_usage_dict(provider_usage)
    assert stats is not None
    assert tracker.get_last_stats() is stats, "get_last_stats 必须返回最近一次记录"
    return _build_token_usage(normalized, stats)

def test_openai_semantics_lands_four_cache_keys():
    usage = _tracked(OPENAI_USAGE, _normalized(10_000, 200))
    assert usage["input"] == 10_000
    assert usage["output"] == 200
    assert usage["total"] == 10_200
    assert usage["cache_read"] == 8_000
    assert usage["cache_write_5m"] == 0
    assert usage["cache_write_1h"] == 0
    assert usage["input_includes_cache"] is True
    # 未命中 = input - read；命中率 = 8000/(8000+2000)
    uncached = usage["input"] - usage["cache_read"]
    assert usage["cache_read"] / (usage["cache_read"] + uncached) == 0.8

def test_anthropic_semantics_lands_three_segments():
    usage = _tracked(ANTHROPIC_USAGE, _normalized(1_000, 200))
    assert usage["input"] == 1_000
    assert usage["cache_read"] == 8_000
    assert usage["cache_write_5m"] == 500
    assert usage["cache_write_1h"] == 0
    assert usage["input_includes_cache"] is False
    # 未命中 = input + write；命中率 = 8000/(8000+1500)
    uncached = usage["input"] + usage["cache_write_5m"] + usage["cache_write_1h"]
    assert usage["cache_read"] / (usage["cache_read"] + uncached) == 8_000 / 9_500

def test_anthropic_nested_cache_creation_splits_5m_and_1h():
    usage = _tracked(ANTHROPIC_NESTED, _normalized(1_000, 200))
    assert usage["cache_read"] == 8_000
    assert usage["cache_write_5m"] == 300
    assert usage["cache_write_1h"] == 100
    assert usage["input_includes_cache"] is False

def test_no_cache_stats_keeps_legacy_shape():
    usage = _build_token_usage(_normalized(123, 4), None)
    assert usage == {"input": 123, "output": 4, "total": 127}
    assert not {"cache_read", "cache_write_5m", "cache_write_1h", "input_includes_cache"} & set(usage)

def test_cache_keys_survive_serde_roundtrip():
    """落库证明：DB 里存的就是 messages 的 zstd blob，4 键必须能原样读回。"""
    from plugins.session_storage.store.serde import deserialize, serialize

    usage = _tracked(OPENAI_USAGE, _normalized(10_000, 200))
    messages = [{"role": "assistant", "content": "ok", "token_usage": usage}]
    back = deserialize(serialize(messages))
    stored = back[0]["token_usage"]
    assert stored["cache_read"] == 8_000
    assert stored["cache_write_5m"] == 0
    assert stored["cache_write_1h"] == 0
    assert stored["input_includes_cache"] is True
