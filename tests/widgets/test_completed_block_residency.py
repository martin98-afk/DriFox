"""流式结束与反复编辑后，旧块不随消息卡一起常驻。"""

import pytest

from plugins.qt_frontend.widgets.render import BlockCache, RenderCtx, render_message


@pytest.mark.parametrize("compact,inline", [(False, False), (True, False), (True, True)])
def test_complete_drops_old_html_and_keeps_current_blocks(compact, inline):
    cache = BlockCache()
    ctx = RenderCtx(compact=compact, inline_groups=inline)
    blocks = [
        {"type": "reasoning", "content": "计划"},
        {"type": "reasoning", "content": "分析"},
        {"type": "tool_result", "name": "read", "tool_call_id": "step", "arguments": {}, "result": "OK"},
        {"type": "text", "text": "开头"},
    ]
    for i in range(8):
        blocks[-1]["text"] = "正文🦊" * 1000 + str(i)
        current = render_message(blocks, ctx, cache=cache)
        assert current == render_message(blocks, ctx)
        assert len(cache) <= len(blocks)
        assert {id(item) for item in cache._items.values()} == {id(item) for item in current.content + current.tool}
        hits = cache.hits
        assert render_message(blocks, ctx, cache=cache) == current
        assert cache.hits == hits + len(blocks)


def test_shared_paragraphs_do_not_keep_an_unrelated_old_block():
    cache = BlockCache()
    ctx = RenderCtx()
    render_message([{"type": "text", "text": "旧版本" * 1000}], ctx, cache=cache)
    current = render_message([{"type": "text", "text": "一样"}] * 2, ctx, cache=cache)
    assert current.content[0] is current.content[1]
    assert list(cache._items.values()) == [current.content[0]]


def test_completed_message_can_release_all_closed_paragraphs():
    cache = BlockCache()
    blocks = [{"type": "text", "text": ("第一行正文" * 40 + "\n\n") * 60 + "尾巴"}]
    render_message(blocks, RenderCtx(streaming=True), cache=cache)
    assert cache.prefix is not None and len(cache) > 1
    result = render_message(blocks, RenderCtx(), cache=cache)
    assert cache.prefix is None and len(cache) == 1
    assert result == render_message(blocks, RenderCtx())
    assert render_message([], RenderCtx(), cache=cache).total_blocks == 0
    assert not cache
