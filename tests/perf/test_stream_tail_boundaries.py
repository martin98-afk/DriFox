"""每次输入只追加一批原文。检查正式化切点始终位于完整段落边界。"""

from statistics import median
from time import perf_counter

import pytest

from plugins.qt_frontend.widgets.stream_scan import StreamScan

pytestmark = pytest.mark.perf


@pytest.mark.parametrize("kind", ["code", "paragraph"])
def test_growing_tail(qapp, kind):
    if kind == "code":
        text = "说明" * 60 + "\n```python\n"
        delta = "    print('正文')\n\n" * 5
        end = "```\n\n"
    else:
        text = "短标题\n\n"
        delta = "继续这段详细文字。" * 20
        end = "\n\n"
    samples = []
    for _ in range(4):
        state = StreamScan.initial()
        body = text
        start = perf_counter()
        for _ in range(500):
            body += delta
            state = state.advance(body)
            assert state.slice_to == 0
        body += end
        state = state.advance(body)
        samples.append(1000 * (perf_counter() - start))
        assert state.slice_to == len(body)
        assert state.tail_cut == state.svg_cut == len(body)
    print(f"{kind} 500 batches median_ms={median(samples[1:]):.3f}")
