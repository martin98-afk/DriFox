"""用实际 Servo 页面测量长回复跨首尾的连续定位，含滚动与同步排版。"""

from statistics import median

import pytest

from plugins.qt_frontend.widgets.message_search import search_highlight_script
from tests.widgets.test_message_search import search_page  # noqa: F401


@pytest.mark.perf
@pytest.mark.parametrize("start", [0, 9999])
def test_search_wrap(search_page, start):  # noqa: F811
    load, js = search_page
    view = load("<p>" + "🐾 log " * 10000 + "</p>")
    view.resize(680, 480)
    view.show()
    js("void document.body.offsetHeight")
    samples = []
    for index in [start, 9999 - start] * 8:
        script = search_highlight_script("log", index)
        top, elapsed = js(
            "(() => {const t=performance.now();const top=" + script + ";return [top, performance.now()-t]})()"
        )
        assert top is not None
        samples.append(elapsed)
    print(
        f"1 万处匹配从 {start} 首次定位 {samples[0]:.2f} ms，首次切换 {samples[1]:.2f} ms，"
        f"首尾往返中位 {median(samples[1:]):.2f} ms，最大 {max(samples[1:]):.2f} ms"
    )
