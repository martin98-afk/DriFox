"""固定负载回放，时间与临时分配独立采样。"""

import tracemalloc
from statistics import median
from time import perf_counter_ns

import pytest

pytestmark = pytest.mark.perf


def _measure(label, action):
    expected = action()
    times = []
    for _ in range(15):
        start = perf_counter_ns()
        result = action()
        times.append(perf_counter_ns() - start)
        assert result == expected
    print(f"{label} median_ms={median(times) / 1e6:.4f}")
    if not tracemalloc.is_tracing():
        tracemalloc.start()
        try:
            action()
            print(f"{label} peak_kib={tracemalloc.get_traced_memory()[1] / 1024:.1f}")
        finally:
            tracemalloc.stop()


def test_stream_tail(qapp):
    from plugins.qt_frontend.widgets import card_render_core as core

    text = "这是一段连续输出的中文正文，包含 English words 和 123。\n" * 800
    _measure("plain", lambda: core._render_inline_tail_uncached(text))
    _measure("reuse", lambda: core._render_inline_tail(text))


def test_tool_signatures():
    from plugins.conversation_engine.core.workers.chat_worker import OpenAIChatWorker

    signature = OpenAIChatWorker._compute_tool_call_signature

    def call(i, size):
        return {"function": {"name": "read", "arguments": '{"i":%d,"text":"%s"}' % (i, "中" * size)}}

    batch = [call(i, 16000) for i in range(24)]
    _measure("large", lambda: signature(batch))
    hot = [call(0, 4000)]
    cold = [[call(i, 10)] for i in range(1, 513)]
    _measure("churn", lambda: [(signature(item), signature(hot)) for item in cold])


def test_contract_lookup(monkeypatch):
    from drifox_zero.capabilities import metadata

    index = {
        f"item.{i}": {"summary": "read" if i == 42 else "list", "contract": {}, "surfaces": [], "id": str(i)}
        for i in range(5000)
    }
    monkeypatch.setattr(metadata, "capability_index", lambda: index)
    metadata._public_index.cache_clear()
    try:
        _measure("lookup", lambda: metadata.search("read"))
        _measure("broad", lambda: metadata.search("list"))
    finally:
        metadata._public_index.cache_clear()


def test_tail_cache_budget_and_syntax(qapp):
    from plugins.qt_frontend.widgets import card_render_core as core

    for marker in ("- x", "+ x", "１. x", "2) x", "---", "http://x", "https://x", "![]", "*", "$", "\\"):
        assert core._has_tail_markup("正文\n   " + marker)
    assert not core._has_tail_markup("x-y + 1.2)\n    - x")
    render = core._render_inline_tail
    core.clear_global_render_cache()
    try:
        assert render("中" * 300000) == "<p>" + "中" * 300000 + "</p>"
        assert render.cache_info().currsize == 0
        for i in range(1000):
            text = "a" * 32 + str(i) + "b" * 32
            assert render(text) == f"<p>{text}</p>"
        assert render.cache_info().currsize == 1
    finally:
        core.clear_global_render_cache()
    assert render.cache_info().currsize == 0


def test_signature_compatibility_and_eviction():
    from hashlib import sha256

    from plugins.conversation_engine.core.workers.chat_worker import (
        OpenAIChatWorker,
        _cached_tool_part,
        _normalize_json_whitespace,
    )

    signature = OpenAIChatWorker._compute_tool_call_signature
    calls = []
    parts = []
    _cached_tool_part.cache_clear()
    try:
        assert signature([]) == sha256(b"").hexdigest()
        for i in range(600):
            name = f"tool{i % 7}"
            args = '{"n": %d, "value": "中 文"}' % i if i else "x" * 9000
            call = {"function": {"name": name, "arguments": args}}
            calls.append(call)
            part = f"{name}|{_normalize_json_whitespace(args)}"
            parts.append(part)
            assert signature([call]) == sha256(part.encode()).hexdigest()
            if not i:
                assert _cached_tool_part.cache_info().currsize == 0
        expected = sha256("\n".join(sorted(parts)).encode()).hexdigest()
        assert signature(calls) == signature(calls[::-1]) == expected
        assert _cached_tool_part.cache_info().currsize == 256
    finally:
        _cached_tool_part.cache_clear()
