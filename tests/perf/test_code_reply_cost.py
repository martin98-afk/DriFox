"""真实 Servo 测量代码长回复的传输量、加载及稳定后重复测高。"""

from statistics import median

import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.perf.test_servo_stream_cadence import stream_card  # noqa: F401

pytestmark = [pytest.mark.perf, pytest.mark.skipif(servo_host_path() is None, reason="需要 Servo 宿主")]


def test_code_reply_height(qtbot, stream_card):  # noqa: F811
    from benchmarks.bench_scene_fluency import _long_md
    from plugins.qt_frontend.widgets.render.block_render import RenderCtx, _render_text_block

    card, js = stream_card
    text = _long_md(48000)
    html = _render_text_block(text, RenderCtx(), True, 0)[0]
    card.append_text(text)
    card.finish_streaming()
    qtbot.waitUntil(
        lambda: js("document.querySelectorAll('.dfx-code').length") == html.count('class="dfx-code"'), timeout=15000
    )
    qtbot.wait(350)
    result = js(
        """(() => {
        const times = [];
        const root = document.getElementById('content-placeholder');
        for (let i=0; i<24; i++) {
            const start = performance.now();
            reportHeight();
            times.push(performance.now()-start);
        }
        return [times, root.textContent.length, document.body.offsetHeight];
    })()""",
        timeout_ms=10000,
    )
    times, length, height = result
    assert length > 40000 and height > 0
    print("CODE_REPLY", len(html.encode()), length, height, median(times), max(times))


def test_code_toolbar_and_summary_refresh(qtbot, stream_card):  # noqa: F811
    card, js = stream_card
    code = "print('你好 🌱 <>&')\n"
    card.append_text("```python\n" + code + "```\n")
    card.finish_streaming()
    qtbot.waitUntil(lambda: js("!!document.querySelector('.dfx-code-bar')"))
    copied, saved = [], []
    card.viewer.codeActionRequested.connect(lambda *args: copied.append(args))
    card.viewer.saveFileRequested.connect(lambda *args: saved.append(args))
    js("document.querySelector('.ci-copy').click(); document.querySelector('.ci-save').click()")
    qtbot.waitUntil(lambda: bool(copied and saved))
    assert copied == [(code, "copy")]
    assert saved == [(code, "python")]
    assert js("""(() => {
        const root = document.getElementById('content-placeholder');
        const read = () => contentSummary(root, 'table', 8, 400);
        root.textContent = 'a'.repeat(5000);
        const first = read();
        if (read() !== first) return false;
        root.firstChild.appendData('x');
        if (read().length !== 5001) return false;
        root.appendChild(document.createElement('table'));
        if (read().length !== 5401) return false;
        root.textContent = '';
        return !read().solid && !root._dfxObserver;
    })()""")


def test_code_theme_changes_in_place(qtbot, stream_card):  # noqa: F811
    """切换高亮配色时复用当前节点并保留代码块的横向阅读位置。"""
    from plugins.qt_frontend.widgets import card_render_core as core

    card, js = stream_card
    code = "def score(x):\n    return x + " + "1 + " * 80 + "1\n"
    card.append_text("```python\n" + code + "```\n")
    card.finish_streaming()
    qtbot.waitUntil(lambda: js("!!document.querySelector('.dfx-code pre')"), timeout=10000)
    qtbot.wait(300)
    original_style = core._current_pygments_style
    try:
        assert js("""(() => {
            const pre = document.querySelector('.dfx-code pre');
            window.testKeyword = [...pre.querySelectorAll('span')].find(el => el.textContent === 'def');
            pre.parentElement.scrollLeft = 64;
            return !!window.testKeyword && pre.parentElement.scrollLeft === 64;
        })()""")
        colors = []
        for light in (False, True, False):
            js(card.viewer._theme_css_js(light))
            colors.append(js("getComputedStyle(window.testKeyword).color"))
            assert js("window.testKeyword.isConnected")
            assert js("document.querySelector('.dfx-code .code-content').scrollLeft") == 64
            assert js("document.querySelector('.dfx-code pre').textContent") == code
        assert colors[0] == colors[2] != colors[1], colors
    finally:
        core.set_pygments_style(original_style)
        js("delete window.testKeyword")
