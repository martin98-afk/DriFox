"""长回复复用后，节点身份、正文和补丁必须与重新计算一致。"""

from dataclasses import replace
from random import Random

import pytest

from plugins.qt_frontend.widgets.render import BlockCache, BlockRender, RenderCtx, diff_renders, render_message
from plugins.qt_frontend.widgets.render.block_render import _block_key_uncached, block_key
from plugins.qt_frontend.widgets.render.blocks import CHAR_COUNT_KEY, HOME_TOOL


def test_reused_text_key_tracks_all_changes():
    block = {"type": "text"}
    for text in ("普通正文", "含 <tool> 的正文", "等长替换", "", "最后一段 <tool>"):
        block["text"] = text
        for size in (0, 1, 3, 3, 0):
            for compact, completed in ((False, True), (False, False), (True, True)):
                ctx = RenderCtx(compact=compact, tool_fingerprints=frozenset(map(str, range(size))))
                expected = _block_key_uncached(block, ctx, completed)
                assert block_key(block, ctx, completed) == block_key(block, ctx, completed) == expected


@pytest.mark.parametrize("compact,inline", [(False, False), (True, False), (True, True), (False, True)])
def test_stream_snapshot_matches_fresh_render(compact, inline):
    ctx = RenderCtx(streaming=True, compact=compact, inline_groups=inline)
    blocks = [{"type": "text", "text": f"段落 {i}"} for i in range(42)]
    blocks.insert(1, {"type": "reasoning", "content": "思考"})
    cache = BlockCache()
    previous = render_message(blocks, ctx, cache=cache, live_index=42, live_html="旧", char_count=True)
    blocks[22]["text"] = "修改中间的段落"
    new = render_message(blocks, ctx, cache=cache, live_index=42, live_html="新", char_count=True, previous=previous)
    raw = [{k: v for k, v in block.items() if not k.startswith("_")} for block in blocks]
    fresh = render_message(raw, ctx, live_index=42, live_html="新", char_count=True)
    assert new == fresh
    assert new.total_blocks == len(blocks)
    assert (new.content[-1].key == CHAR_COUNT_KEY) is not inline
    assert len(new.tool) == int(compact and not inline)


def test_patch_matches_identity_scan_for_shared_prefix_and_suffix():
    rng = Random(20261228)
    for count in (0, 1, 31, 32, 33, 127, 1500):
        old = tuple(BlockRender("text", str(i), "已渲染") for i in range(count))
        for _ in range(40):
            items = list(old)
            if items:
                pos = rng.randrange(count)
                # HTML 单独变化时，live 节点由专用通道更新，不能因此重建。
                items[pos] = replace(items[pos], html="增量")
                pos = rng.randrange(count)
                items[pos] = replace(items[pos], home=HOME_TOOL)
            start = rng.randrange(count + 1)
            items[start : start + rng.randrange(3)] = [BlockRender("tool", "new", "")] * rng.randrange(3)
            new = tuple(items)
            left = [b.identity for b in old]
            right = [b.identity for b in new]
            base = 0
            while base < min(len(left), len(right)) and left[base] == right[base]:
                base += 1
            while min(len(left), len(right)) > base and left[-1] == right[-1]:
                left.pop()
                right.pop()
            patch = diff_renders(old, new)
            assert (patch.base, patch.delete, patch.items) == (base, len(left) - base, new[base : len(right)])
