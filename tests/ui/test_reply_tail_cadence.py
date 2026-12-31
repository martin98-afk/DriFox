"""用 Servo 的真实正文队列区分首包和末包，核对中间帧与最终内容。"""

import pytest

from plugins.qt_frontend.utils.design_tokens import Animations
from tests.ui.test_history_first_paint import _reset_to_empty_session

pytestmark = pytest.mark.ui


@pytest.mark.parametrize("reduced", [False, True])
def test_visible_reply_does_not_restart_first_packet_on_finish(ui_app, qtbot, reduced):
    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(chat)
    card = chat._append_assistant_message()
    card.start_streaming_anim()
    prefix = "开头已经显示。"
    card.append_text(prefix)
    qtbot.waitUntil(lambda: bool(card.viewer and card.viewer._is_js_ready))
    js = card.viewer._run_js_sync
    root = "document.getElementById('content-placeholder')"
    had_reduced = js("document.documentElement.hasAttribute('data-reduce-motion')")
    try:
        qtbot.waitUntil(lambda: prefix in (js(f"{root}.textContent") or ""))
        qtbot.wait(320)  # 末包跨过普通流式包的间隔门限。
        if reduced and not had_reduced:
            js("document.documentElement.setAttribute('data-reduce-motion', '')")
        js("""(() => {
            const root = document.getElementById('content-placeholder');
            window.finishSamples = [];
            window.finishProbe = new MutationObserver(() => {
                const state = window._v2tw;
                finishSamples.push([root.textContent.trim(), state.buf.length, state.rampUntil - state.last,
                    state.drainBy - state.last, performance.now()]);
            });
            finishProbe.observe(root, {subtree:true, childList:true, characterData:true});
        })()""")
        tail = "收尾的表情🌱和文字连续显示。" * 26
        card.append_text(tail)
        card.finish_streaming()
        qtbot.waitUntil(lambda: js("finishSamples.at(-1)?.[0]") == prefix + tail, timeout=5000)
        samples = js("finishSamples")
        print("TAIL ms", round(samples[-1][-1] - samples[0][-1], 2), "frames", len(samples))
        assert not samples[-1][1]
        assert all((prefix + tail).startswith(row[0]) for row in samples)
        assert all(b[0].startswith(a[0]) for a, b in zip(samples, samples[1:]))
        if reduced or had_reduced:
            assert all(not row[1] for row in samples)
        elif not js("matchMedia('(prefers-reduced-motion: reduce)').matches") and Animations.motion_enabled():
            queued = [row for row in samples if row[1]]
            assert queued and queued[0][2] <= 0
            assert 0 < queued[0][3] <= Animations.HOVER_MS + 1
    finally:
        js("window.finishProbe?.disconnect(); delete window.finishProbe; delete window.finishSamples;")
        if reduced and not had_reduced:
            js("document.documentElement.removeAttribute('data-reduce-motion')")
        _reset_to_empty_session(chat)
