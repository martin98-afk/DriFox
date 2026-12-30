"""工具回放缓存只保留派生内容，容量不足时仍显示完整工具输出。"""

import sys
from types import SimpleNamespace
from typing import cast

from plugins.qt_frontend.widgets import _bounded_caches as caches
from plugins.qt_frontend.widgets import message_card


def _card(blocks, cache):
    # 只走消息拼接路径，避免引入窗口和 Servo 的额外成本。
    card = SimpleNamespace(
        _content_data=blocks, viewer=SimpleNamespace(_tool_md_cache=cache), _solidify_text_blocks=lambda: None
    )
    return cast(message_card.MessageCard, card)


def _size(cache):
    return sum(sys.getsizeof(key) + sys.getsizeof(value) for key, value in cache.items())


def test_overwrite_and_oversize_never_leave_stale_tool_text(monkeypatch):
    cache = caches._BoundedToolMdCache()
    wide = "🦊" * 100
    monkeypatch.setattr(caches, "_MAX_TOOL_MD_BYTES", _size({"a": wide, "b": "new"}))
    cache["a"] = "old"
    cache["c"] = "old"
    cache["b"] = "new"
    cache["a"] = wide
    assert cache == {"a": wide, "b": "new"}
    cache["b"] = wide * 2
    assert cache == {"a": wide}
    cache.pop("a")
    cache["d"] = wide
    assert cache == {"d": wide}
    cache.clear()
    assert not cache


def test_replay_does_not_replace_later_cache_hits(monkeypatch):
    cache = caches._BoundedToolMdCache()
    blocks = [{"type": "tool_result", "name": "read", "tool_call_id": str(i), "result": str(i)} for i in range(40)]
    blocks.append({"type": "text", "text": "已结束"})
    original = message_card.content_to_markdown
    expected = original(blocks)
    calls = []

    def convert(batch):
        calls.append(batch[0]["tool_call_id"])
        return original(batch)

    for block in blocks[:-1]:
        cache[block["tool_call_id"]] = original([block])
    saved = cache.copy()
    monkeypatch.setattr(message_card, "content_to_markdown", convert)
    card = _card(blocks, cache)
    for _ in range(3):
        calls.clear()
        assert message_card.MessageCard._build_incremental_md(card) == expected
        assert calls == list(map(str, range(8)))
        assert cache == saved


def test_oversized_diff_can_be_rebuilt_after_cache_miss(monkeypatch):
    cache = caches._BoundedToolMdCache()
    monkeypatch.setattr(caches, "_MAX_TOOL_MD_BYTES", 512)
    blocks = [
        {
            "type": "tool_result",
            "name": "edit",
            "diff": "- 旧内容\n+ 大块改动🦊\n" * 300,
            "tool_call_id": "large-edit",
        }
    ]
    expected = message_card.content_to_markdown(blocks)
    assert blocks[0]["diff"].strip() in expected
    cache["large-edit"] = expected
    card = _card(blocks, cache)
    assert message_card.MessageCard._build_incremental_md(card) == expected
    assert not cache


def test_lazy_tool_body_uses_newer_message_when_previous_frame_is_visible(monkeypatch):
    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer

    cache = caches._BoundedToolMdCache()
    monkeypatch.setattr(caches, "_MAX_TOOL_MD_BYTES", 512)
    blocks = [{"type": "tool_result", "name": "bash", "tool_call_id": "large", "result": "内容🦊" * 100}]
    fresh = message_card.content_to_markdown(blocks)
    cache["large"] = fresh
    assert not cache
    previous = "仍在显示上一帧"
    stub = SimpleNamespace(
        _tool_md_cache=cache, _render_v2=False, _markdown_text=previous, _lazy_markdown_cb=lambda: fresh
    )
    viewer = cast(CodeWebViewer, stub)
    assert CodeWebViewer._find_tool_body_segment(viewer, "large") == fresh.strip()
    # 尚未按新快照完成渲染，不改写上一帧的差量基线。
    assert stub._markdown_text == previous


def test_block_renderer_defers_conversion_until_requested(qapp, monkeypatch):
    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer
    from tests.widgets.test_v2_tool_streaming_block import _make_card

    card = _make_card()
    cache = caches._BoundedToolMdCache()
    cache["large"] = "过时的工具结果"
    monkeypatch.setattr(card.viewer, "_tool_md_cache", cache, raising=False)
    monkeypatch.setattr(card.viewer, "_v2_blocks", lambda: card._content_data, raising=False)
    original = message_card.content_to_markdown
    calls = []

    def tracked(blocks):
        calls.append(blocks)
        return original(blocks)

    monkeypatch.setattr(message_card, "content_to_markdown", tracked)
    card.append_tool_result("bash", {"path": "foo.py"}, "完整结果🦊" * 2000, True, "large")
    assert not calls and not cache
    expected = original(card._content_data)
    assert CodeWebViewer._find_tool_body_segment(card.viewer, "large") == expected.strip()
    assert card._build_incremental_md() == expected
    assert cache["large"] == expected
