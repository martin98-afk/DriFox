"""订阅驻留和长工具文本处理的离屏基准，耗时仅作同机比较。"""

import tracemalloc
import weakref
from statistics import median
from time import perf_counter_ns

import pytest

from drifox_zero import Context

pytestmark = pytest.mark.perf


def _measure(label, run, expected):
    samples = []
    for _ in range(13):
        start = perf_counter_ns()
        actual = run()
        samples.append((perf_counter_ns() - start) / 1e6)
        assert actual == expected
    tracemalloc.start()
    try:
        assert run() == expected
        print(f"{label} median_ms={median(samples[2:]):.3f} peak_bytes={tracemalloc.get_traced_memory()[1]}")
    finally:
        tracemalloc.stop()


def test_listener_footprint():
    ctx = Context()
    tracemalloc.start()
    try:
        for _ in range(4096):
            ctx.on("chunk", str)
        print(f"4096 listeners retained_bytes={tracemalloc.get_traced_memory()[0]}")
        assert ctx.emit("chunk", 1) == ["1"] * 4096
    finally:
        tracemalloc.stop()
        ctx.dispose()
    assert not ctx.registry._listeners


def test_stream_text(qapp):
    from plugins.conversation_engine.core.conversation.message_content import _sanitize_rendering_string
    from plugins.qt_frontend.widgets.card_render_core import _sanitize_incomplete_markdown

    text = "    if value < limit: process(value)\n" * 20000
    code = "## 示例\n\n```py\n" + text
    _measure("open fence", lambda: _sanitize_incomplete_markdown(code), code + "\n```")
    closed = code + "```\n#42"
    _measure("closed fence", lambda: _sanitize_incomplete_markdown(closed), code + "```\n\\#42")
    _measure("tool source", lambda: _sanitize_rendering_string(text), text)
    _measure("tool markdown", lambda: _sanitize_rendering_string(code), code.replace("```", ""))


def test_listener_turnover():
    ctx = Context()
    try:
        for _ in range(100):
            callbacks = [lambda: 1 for _ in range(1000)]
            refs = [weakref.ref(callback) for callback in callbacks]
            stops = [ctx.on("tick", callback, once=i % 2 == 0) for i, callback in enumerate(callbacks)]
            del callbacks
            assert ctx.emit("tick") == [1] * 1000
            for stop in stops:
                stop()
            assert not ctx.registry._listeners
            assert not ctx._scope._callbacks
            assert all(ref() is None for ref in refs)
    finally:
        ctx.dispose()
