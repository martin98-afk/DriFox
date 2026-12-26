"""按固定包大小回放不断增长的表格和列表，统计主线程 Markdown 转换量与同步时间。"""

from statistics import median
from time import perf_counter

import pytest

from app.widgets import card_viewers
from tests.widgets.test_v2_stream_reveal_slice import _make_viewer

pytestmark = pytest.mark.perf


@pytest.mark.parametrize("kind", ["table", "list"])
def test_growing_rows(qapp, monkeypatch, kind):
    if kind == "table":
        source = "| 参数 | 默认 | 说明 |\n|---|---|---|\n" + "".join(
            f"| 参数{i} | 0.1 | **动态值** |\n" for i in range(420)
        )
    else:
        source = "".join(f"- **测试** {i}. 需要检查这段文字的渲染速度。\n" for i in range(390))
    blocks = [{"type": "text", "text": ""}]
    viewer = _make_viewer(monkeypatch, blocks)
    sizes = []
    render = card_viewers._render_inline_tail

    def trace(text, **kwargs):
        sizes.append(len(text))
        return render(text, **kwargs)

    monkeypatch.setattr(card_viewers, "_render_inline_tail", trace)
    samples = []
    for end in range(120, len(source) + 120, 120):
        blocks[0]["text"] = source[:end]
        start = perf_counter()
        assert viewer._perform_update_v2()
        samples.append((perf_counter() - start) * 1000)
    assert viewer._v2_live_sent == source
    print(
        f"{kind} 转换 {sum(sizes)} 字，合计 {sum(samples):.2f} ms，"
        f"末 40 包中位 {median(samples[-40:]):.3f} ms，P95 {sorted(samples)[int(0.95 * len(samples))]:.3f} ms"
    )
