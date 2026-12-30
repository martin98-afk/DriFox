"""长回复边界和会话指纹留存。显式运行 pytest -s -m perf 查看数据。"""

import gc
import statistics
import time
import tracemalloc
from collections import OrderedDict

import pytest
from markdown import Markdown

from plugins.conversation_engine.core.workers import prompt_prefix
from plugins.qt_frontend.widgets.card_markdown import new_card_markdown

pytestmark = pytest.mark.perf


@pytest.mark.parametrize(
    "tail",
    [
        "[示例",
        "[示例](https://example.org/abc",
        "[示例](https://example.org/a_b?q=1&v=2",
        "![图](https://example.org/a_b/c_d.png?size=2&v=2",
        "![图](https://example.org/img.png)",
    ],
)
def test_stream_link_tail(tail):
    source = "阅读 **说明**、[详情](https://example.org/a_b?q=1&v=2) 和 `code`。" * 300 + tail
    reference = Markdown(extensions=["fenced_code", "nl2br", "tables"], output_format="html")
    expected = reference.convert(source)
    parser = new_card_markdown()
    samples = []
    for _ in range(5):
        start = time.perf_counter_ns()
        actual = parser.reset().convert(source)
        samples.append((time.perf_counter_ns() - start) / 1e6)
        assert actual == expected
    print(f"流式末尾 {tail!r} 长度 {len(source)} 中位耗时 {statistics.median(samples):.2f} ms")


def test_retained_prefix_memory(monkeypatch):
    # 输入和模块首载不计入缓存。对照组保留每个会话原始的 Prefix 对象。
    body = {"messages": [{"role": ("assistant", "user")[i % 2], "content": f"消息内容{i}"} for i in range(4096)]}

    def snapshot():
        return prompt_prefix.snapshot("openai_chat", {}, body)

    cache = OrderedDict()
    monkeypatch.setattr(prompt_prefix, "_recent", cache)
    prompt_prefix.compare_and_store("warmup", snapshot())
    cache.clear()

    def retained(compact):
        gc.collect()
        start = tracemalloc.get_traced_memory()[0]
        for i in range(32):
            if compact:
                assert prompt_prefix.compare_and_store(str(i), snapshot())["change"] == "first"
            else:
                cache[hash(str(i))] = snapshot()
        gc.collect()
        size = tracemalloc.get_traced_memory()[0] - start
        assert len(cache) == 32
        cache.clear()
        return size

    tracing = tracemalloc.is_tracing()
    if not tracing:
        tracemalloc.start()
    try:
        full = retained(False)
        packed = retained(True)
    finally:
        if not tracing:
            tracemalloc.stop()
    print(f"32 × 4096 条消息，原始指纹 {full:,} B，紧凑指纹 {packed:,} B")
    assert 0 < packed < full / 3
