"""分段流式渲染的每次补丁都应让已挂载节点追上最新 HTML。"""

import pytest

from plugins.qt_frontend.widgets.card_render_core import _tool_fingerprint
from plugins.qt_frontend.widgets.render import BlockCache, RenderCtx, diff_message, render_message


def _apply_content_patch(old, new):
    patch, _ = diff_message(old, new)
    applied = old.content[: patch.base] + patch.items + old.content[patch.base + patch.delete :]
    assert applied == new.content
    return patch


@pytest.mark.parametrize("intro", ["", "开头。\n\n"], ids=["single", "split"])
def test_pending_tool_disappears_when_its_matching_result_arrives(qapp, intro):
    cache = BlockCache()
    blocks = [{"type": "text", "text": intro + "<tool>\nname: read\nargs: {}"}]
    old = render_message(blocks, RenderCtx(streaming=True), cache=cache)
    assert "接收中" in old.content[-1].html
    for name in ("read", "write", "read"):
        ctx = RenderCtx(streaming=True, tool_fingerprints=frozenset({_tool_fingerprint(name, {})}))
        new = render_message(blocks, ctx, cache=cache, previous=old)
        assert ("接收中" in new.content[-1].html) == (name == "write")
        patch = _apply_content_patch(old, new)
        assert patch.base == len(old.content) - 1
        old = new


@pytest.mark.parametrize("trailing", ["", "\n\n结束"], ids=["tail", "complete"])
def test_shifted_think_ordinal_replaces_only_the_affected_segment(qapp, trailing):
    ctx = RenderCtx(streaming=True, compact=True)
    cache = BlockCache()
    active = {"type": "text", "text": "开头。\n\n<think>内容</think>" + trailing}
    old = render_message([active], ctx, cache=cache)
    prior = {"type": "reasoning", "content": "先前的思考"}
    for blocks, ordinal in (([prior, active], 1), ([active], 0)):
        new = render_message(blocks, ctx, cache=cache, previous=old)
        assert f'data-flip-key="think-{ordinal}"' in new.content[1].html
        patch = _apply_content_patch(old, new)
        assert (patch.base, patch.delete, len(patch.items)) == (1, 1, 1)
        old = new


@pytest.mark.parametrize(
    "replacement",
    [[], [{"type": "text", "text": "短回复"}], [{"type": "reasoning", "content": "新思考"}]],
    ids=["empty", "text", "reasoning"],
)
def test_stream_reset_releases_the_old_paragraph_index(qapp, replacement):
    ctx = RenderCtx(streaming=True)
    cache = BlockCache()
    blocks = [{"type": "text", "text": ("很长的前缀" * 100 + "\n\n") * 60}]
    old = render_message(blocks, ctx, cache=cache)
    assert cache.prefix is not None
    new = render_message(replacement, ctx, cache=cache, previous=old)
    assert new == render_message(replacement, ctx)
    assert cache.prefix is None
