"""用真实 Servo 复现上批列表未揭示完就有下一批到达的情况。"""

from statistics import median

import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.perf.test_servo_stream_cadence import stream_card  # noqa: F401

pytestmark = [pytest.mark.perf, pytest.mark.skipif(servo_host_path() is None, reason="需要 Servo 宿主")]


@pytest.mark.parametrize("size", [100, 400])
def test_burst_during_list_reveal(qtbot, stream_card, size):  # noqa: F811
    card, js = stream_card
    card.append_text("".join(f"- **检查** {i} 项描述 `flag_{i}` 🌿\n" for i in range(size)))
    qtbot.waitUntil(
        lambda: (
            js(f"document.querySelectorAll('.v2-live-text li').length === {size} && !window._v2tw.buf.length") is True
        ),
        timeout=10000,
    )
    # 同一 JS 任务内连发，固定每次追加时动画尚未结束，避免机器负载影响样本边界。
    result = js(
        r"""(() => {
            const live = document.querySelector('.v2-live-text');
            const key = live.closest('[data-block-key]').getAttribute('data-block-key');
            const st = window._v2tw;
            if ((window._dfxMotion || matchMedia('(prefers-reduced-motion: reduce)')).matches) return 'reduced';
            const update = html => window._v2LiveTailHtml('content-placeholder', key, html, true, 'list');
            let prefix = live.innerHTML.split('</ul>')[0];
            const samples = [];
            const first = live.querySelector('li');
            let kept = 0;
            for (let i = 0; i < 21; i++) {
                prefix += '<li><strong>追加</strong> ' + i + ' 核对尾行 <code>value</code> 🌿</li>\n';
                const html = prefix + '</ul>';
                const start = performance.now();
                update(html);
                void live.offsetHeight;
                if (i) samples.push(performance.now()-start);
                if (first === live.querySelector('li')) kept++;
                if (!st.buf.length) return '未进入逐字动画';
            }
            window._v2LiveFlush();
            return [samples, kept, live.innerHTML === prefix + '</ul>'];
        })()""",
        timeout_ms=10000,
    )
    if result == "reduced":
        pytest.skip("系统关闭动效")
    assert isinstance(result, list), result
    samples, kept, matched = result
    print(
        f"{size} 行，追加排版中位 {median(samples):.2f} ms，最大 {max(samples):.2f} ms，"
        f"首行保留 {kept}/21，全文一致 {matched}"
    )
    assert matched
    assert kept == 21
