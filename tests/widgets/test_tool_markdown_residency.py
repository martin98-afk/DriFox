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
