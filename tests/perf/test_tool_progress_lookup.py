"""隔离工具进度更新的数据层开销和卡片释放后留下的引用。"""

import weakref
from statistics import median
from time import perf_counter_ns

import pytest

pytestmark = pytest.mark.perf


def test_progress_in_long_card(qapp, qtbot):
    from plugins.qt_frontend.widgets.message_card import MessageCard

    card = MessageCard(role="assistant")
    qtbot.addWidget(card)
    card._content_data = [{"type": "text", "content": str(i)} for i in range(2000)]
    card.update_tool_streaming("t", "read")
    card._upsert_tool_streaming_block("t", "read", "读取中")
    original = card._content_data[-1]
    samples = []
    for _ in range(7):
        start = perf_counter_ns()
        for i in range(500):
            card._upsert_tool_streaming_block("t", "read", "读取中", char_count=i)
        samples.append((perf_counter_ns() - start) / 1e6)
        assert card._content_data[-1] is original and original["char_count"] == 499
    print(f"2000 个历史块后 500 次工具进度更新，中位 {median(samples[1:]):.3f} ms")
    # 并行任务插入内容后，旧位置可能是另一项仍在运行的工具。
    other = {"type": "tool_streaming", "tool_call_id": "other", "char_count": 1}
    card._content_data.insert(0, {"type": "text", "content": "前插"})
    card._content_data.insert(2000, other)
    card._upsert_tool_streaming_block("t", "read", "读取中", char_count=500)
    assert original["char_count"] == 500 and other["char_count"] == 1
    assert card._tool_anchor_pos("t") == 2002


def test_cleanup_releases_tool_anchor(qapp, qtbot):
    from plugins.qt_frontend.widgets.message_card import MessageCard

    class Block(dict):
        pass

    card = MessageCard(role="assistant")
    qtbot.addWidget(card)
    card._content_data = [Block(type="text", content="x" * (8 * 1024 * 1024))]
    block = weakref.ref(card._content_data[0])
    card.update_tool_streaming("t", "read")
    assert card._tool_anchor_refs["t"] is block()
    card.cleanup()
    assert block() is None
