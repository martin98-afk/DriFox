"""离屏复测，耗时只用于同机比较。"""

import tracemalloc
import weakref
from statistics import median
from time import perf_counter

import pytest

from drifox_zero import Context

pytestmark = pytest.mark.perf


def test_stable_prefix(qapp):
    from plugins.qt_frontend.widgets import markdown_block_viewer as viewer

    prefix = "Streaming **text** 流式内容。\n\n" * 2500
    viewer._HTML_PREFIX_CACHE.clear()
    expected = viewer._md_to_html(prefix + "tail 0")
    assert viewer._md_to_html_incremental(prefix + "tail 0") == expected
    samples = []
    for i in range(1, 61):
        start = perf_counter()
        html = viewer._md_to_html_incremental(prefix + f"tail {i}")
        samples.append(perf_counter() - start)
        assert html == expected.replace("tail 0", f"tail {i}")
    print(f"prefix median_ms={median(samples) * 1000:.3f}")


def test_listener_snapshot():
    ctx = Context()
    try:
        callbacks = [lambda: 1 for _ in range(4096)]
        refs = [weakref.ref(fn) for fn in callbacks]
        stops = [ctx.on("tick", fn) for fn in callbacks]
        del callbacks
        snapshot = ctx._listeners("tick")
        for stop in stops:
            stop()
        print("snapshot retained callbacks", sum(ref() is not None for ref in refs))
        assert all(listener.take() is None for listener in snapshot)
        assert all(ref() is None for ref in refs)
    finally:
        ctx.dispose()


def test_large_tool_arguments():
    from plugins.conversation_engine.core.conversation.message_content import content_to_markdown

    def render(size):
        payload = ["可见", "🦊" * size]
        return content_to_markdown([{"type": "tool_result", "name": "bulk", "arguments": {"payload": payload}}])

    expected = render(60000)
    assert "可见" in expected
    samples = []
    for _ in range(9):
        start = perf_counter()
        assert render(1000000) == expected
        samples.append(perf_counter() - start)
    tracemalloc.start()
    try:
        assert render(1000000) == expected
        print(f"tool median_ms={median(samples) * 1000:.3f} peak_bytes={tracemalloc.get_traced_memory()[1]}")
    finally:
        tracemalloc.stop()


@pytest.mark.parametrize("block, merge", [("- 项目", True), ("> 引用", True), ("    缩进", True), ("段落", False)])
def test_list_after_blank_blocks(block, merge):
    from plugins.qt_frontend.widgets.markdown_block_viewer import _last_top_block_opens_mergeable

    prefix = "正文" * 30000 + "\n\n" + block + "\n\n" + " \n\n" * 1000
    assert _last_top_block_opens_mergeable(prefix) is merge
