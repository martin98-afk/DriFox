"""用真实离屏消息卡记录连续小包的可见文字更新间隔和最后一包的追赶耗时。"""

import statistics

import pytest

from app.widgets.message_card import MessageCard
from app.widgets.servo_view import servo_host_path

pytestmark = [pytest.mark.perf, pytest.mark.skipif(servo_host_path() is None, reason="需要 Servo 宿主")]


@pytest.fixture
def stream_card(qtbot):
    card = MessageCard("assistant", animate_entry=False)
    card.resize(660, 340)
    card.show()
    card.ensure_rendered()
    view = card.viewer
    js = view._run_js_sync
    try:
        qtbot.waitUntil(lambda: view._is_js_ready, timeout=15000)
        card.start_streaming_anim()
        yield card, js
    finally:
        # 池化的页面可能被下一条消息复用，观察器不能跨用例采样。
        js(
            "window.cadenceObserver?.disconnect(); delete window.cadenceObserver;"
            "delete window.cadenceSamples; delete window.arrivals"
        )
        card.cleanup()
        card.close()
        card.deleteLater()


@pytest.mark.parametrize("size, interval, reasoning", [(4, 90, False), (14, 90, False), (1, 35, False), (4, 90, True)])
def test_stream_cadence(qtbot, stream_card, size, interval, reasoning):
    card, js = stream_card
    if js("matchMedia('(prefers-reduced-motion: reduce)').matches"):
        pytest.skip("系统关闭动效")
    js("""window.cadenceSamples = [];
        window.arrivals = [];
        window.cadenceObserver = new MutationObserver(() => {
            const el = document.querySelector('.v2-live-text');
            if (el && el.textContent.length !== cadenceSamples.at(-1)?.[1])
                cadenceSamples.push([performance.now(), el.textContent.length]);
        });
        cadenceObserver.observe(document.body, {childList:true, characterData:true, subtree:true});""")
    append = card.append_reasoning if reasoning else card.append_text
    chunks = [chr(0x4E00 + i) * size for i in range(24)]
    for i, chunk in enumerate(chunks):
        if i:
            qtbot.wait(interval)
        card.viewer.page().runJavaScript("arrivals.push(performance.now())")
        append(chunk)
    expected = "".join(chunks)
    qtbot.waitUntil(lambda: js("document.querySelector('.v2-live-text')?.textContent") == expected, timeout=5000)
    samples, arrivals = js("[cadenceSamples, arrivals]")
    gaps = [b[0] - a[0] for a, b in zip(samples, samples[1:])]
    assert samples[-1][1] == len(expected)
    assert all(a[1] < b[1] for a, b in zip(samples, samples[1:]))
    assert not js("window._v2tw.buf.length")
    p95 = statistics.quantiles(gaps, n=20, method="inclusive")[-1]
    print(
        f"size={size} interval={interval} reasoning={reasoning} updates={len(samples)} "
        f"gap_p95={p95:.1f}ms max_gap={max(gaps):.1f}ms first={samples[0][0] - arrivals[0]:.1f}ms "
        f"drain={samples[-1][0] - arrivals[-1]:.1f}ms"
    )
    card.finish_streaming()


def test_single_batch_and_finish_in_same_turn(qtbot, stream_card):
    """末包和完成信号连发时，完成态接续首帧，不能瞬间整段跳出或丢字。"""
    card, js = stream_card
    js("""window.cadenceSamples = [];
        (() => {
            const root = document.querySelector('#content-placeholder');
            window.cadenceObserver = new MutationObserver(() => cadenceSamples.push(root.textContent.trim()));
            cadenceObserver.observe(root, {childList:true, characterData:true, subtree:true});
        })();""")
    expected = "开头🌱和末尾都要完整。" * 24
    card.append_text(expected)
    card.finish_streaming()
    qtbot.waitUntil(lambda: js("cadenceSamples.at(-1)") == expected, timeout=5000)
    if not js("matchMedia('(prefers-reduced-motion: reduce)').matches"):
        nonempty = [s for s in js("cadenceSamples") if s]
        assert len(set(nonempty)) >= 4
        assert all(b.startswith(a) for a, b in zip(nonempty, nonempty[1:]))
    assert not js("window._v2tw.buf.length")


def test_formatted_first_batch_keeps_emoji_intact(qtbot, stream_card):
    """首批源文本只露出一个字符，转成富文本后这个位置落在代理对中间。"""
    card, js = stream_card
    js("""window.cadenceSamples = [];
        window.cadenceObserver = new MutationObserver(() => {
            const strong = document.querySelector('.v2-live-text strong');
            if (strong) cadenceSamples.push(strong.textContent.length);
        });
        cadenceObserver.observe(document.body, {childList:true, characterData:true, subtree:true});""")
    card.append_text("**🌱**说明")
    qtbot.waitUntil(lambda: js("document.querySelector('.v2-live-text')?.textContent") == "🌱说明")
    assert set(js("cadenceSamples")) == {2}
    card.finish_streaming()
