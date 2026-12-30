"""合成插件目录、离屏消息分段与 SQLite 历史搜索。耗时仅作本机对比。"""

from statistics import median
from time import perf_counter_ns

import pytest

from tests.core.test_storage_engine_fast_paths import history as history

pytestmark = pytest.mark.perf


def _measure(label, action):
    result = action()
    samples = []
    for _ in range(13):
        start = perf_counter_ns()
        result = action()
        samples.append((perf_counter_ns() - start) / 1e6)
    print(f"{label} median_ms={median(samples):.3f}")
    return result


def test_catalog_build(monkeypatch):
    from plugins.tool_backend.toolkit.capability_index import CapabilityIndex

    monkeypatch.delenv("DRIFOX_CAPABILITY_ENCODER", raising=False)
    rows = [
        ("tool", f"queryTicket_{i}", ("", f"find_ticket_{i}"), "core", f"查询工单状态 {i} Find a ticket by ID")
        for i in range(4000)
    ]
    index = _measure("4000 distinct tools", lambda: CapabilityIndex(rows))
    assert index.keys == [(kind, name) for kind, name, *_ in rows]
    assert index.rank("queryTicket_311", CapabilityIndex([]))[0] == ("tool", "queryTicket_311")


def test_stream_paragraphs(qapp):
    from plugins.qt_frontend.widgets.card_render_core import _extract_closed_segments

    pieces = [f"第 {i} 段。使用 **Markdown** 和 `code_{i}`，测试单行正文。\n第二行" for i in range(2000)]
    prefix = "\n\n".join(pieces) + "\n\n"
    text = prefix + "\n\n尾段仍在增长"
    actual = _measure("2000 paragraphs", lambda: _extract_closed_segments(text))
    assert actual == (len(prefix), pieces)


def test_history_search(history):
    from tests.core.test_storage_engine_fast_paths import msg, put

    messages = [msg(f"日常对话 {i % 40}") for i in range(20_000)]
    messages[20] = msg("search term 1")
    messages[80] = msg("search term 2")
    messages[100] = messages[20]
    put(history, "long", messages)
    for needle, expected in (("search term", 100), ("日常对话", len(messages) - 1)):
        hits = _measure(needle, lambda: history.search_session_content(needle, session_ids=["long"]))
        assert [hit["message_index"] for hit in hits] == [expected]
