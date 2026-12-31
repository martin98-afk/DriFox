"""同一流式消息内清退旧版本，保留段落顺序和当前画面。"""

from sys import getsizeof

import pytest

from plugins.qt_frontend.widgets.render import BlockCache, RenderCtx, render_message
from plugins.qt_frontend.widgets.render import cache as cache_module
from plugins.qt_frontend.widgets.render.blocks import KIND_CUSTOM, KIND_TEXT, BlockRender
from plugins.qt_frontend.widgets.render.cache import SegmentPrefix


@pytest.mark.parametrize("compact,inline", [(False, False), (True, False), (True, True)])
def test_stream_sweep_preserves_output_and_only_discards_stale_html(monkeypatch, compact, inline):
    monkeypatch.setattr(cache_module, "_SWEEP_BYTES", 8192)
    ctx = RenderCtx(streaming=True, compact=compact, inline_groups=inline)
    cache = BlockCache()
    prior = None
    for i in range(30):
        blocks = [
            {"type": "text", "text": "固定的**开头**"},
            {"type": "text", "text": "🦊浏览" * 640 + str(i)},
            {"type": "text", "text": "下一段"},
        ]
        current = render_message(blocks, ctx, cache=cache, previous=prior)
        assert current == render_message(blocks, ctx)
        if prior:
            assert current.content[0] is prior.content[0]
        prior = current
        active = {id(item) for item in current.content + current.tool}
        stale = sum(getsizeof(item.html) for item in cache._items.values() if id(item) not in active)
        assert stale < 8192
    render_message([], RenderCtx(), cache=cache)
    assert not cache


def test_big_block_replaced_by_short_text_does_not_wait_for_another_half_mib():
    cache = BlockCache()
    big = BlockRender(KIND_TEXT, "long", "a" * 1024**2)
    small = BlockRender(KIND_TEXT, "short", "b")
    cache.put("long", big)
    cache.trim_stream([big, big])
    cache.trim_stream([big])
    assert cache.get("long") is big
    cache.put("short", small)
    cache.trim_stream([small])
    assert cache.get("long") is None
    assert cache.get("short") is small
    cache.trim_stream([])
    assert not cache


def test_resume_copies_list_and_respects_replacement_eviction_and_clear():
    cache = BlockCache(max_entries=2)
    a = BlockRender(KIND_TEXT, "a", "正文")
    b = BlockRender(KIND_TEXT, "b", "内容")
    cache.put("a", a)
    cache.put("b", b)
    prefix = SegmentPrefix("x", False, (), 0, ("a", "b"), 0)
    cache.resume(prefix, (), 0).clear()
    assert cache.resume(prefix, (), 0) == [a, b]
    assert cache.hits == 4
    assert cache.get("a") is a
    assert cache.resume(prefix, (), 0) == [a, b]
    cache.put("c", BlockRender(KIND_TEXT, "c", "淘汰前缀首项"))
    assert cache.resume(prefix, (), 0) == []
    updated = BlockRender(KIND_CUSTOM, "a", "重载后")
    cache.put("a", updated)
    cache.put("b", b)
    assert cache.resume(prefix, (), 0) == [updated, b]
    cache.invalidate_custom()
    assert cache.resume(prefix, (), 0) == []
    cache.put("a", a)
    assert cache.resume(prefix, (), 0) == [a, b]
    cache.retain_rendered([a])
    assert cache.resume(prefix, (), 0) == []
    cache.put("b", b)
    assert cache.resume(prefix, (), 0) == [a, b]
    cache.clear()
    assert cache.resume(prefix, (), 0) == []
