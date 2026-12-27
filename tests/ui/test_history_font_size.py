import pytest


@pytest.mark.ui
def test_history_body_uses_same_font_and_viewport_as_new_reply(ui_app, qtbot):
    from PyQt5.QtCore import QPoint, QPointF, Qt
    from PyQt5.QtGui import QNativeGestureEvent, QWheelEvent
    from PyQt5.QtWidgets import QApplication

    from plugins.qt_frontend.utils.design_tokens import scale_font_size
    from tests.ui.test_history_first_paint import _reset_to_empty_session, _seed_history

    mw = ui_app["chat_window"]
    _reset_to_empty_session(mw)
    phrase = "正文宽度测量 Aa0123456789"
    fresh = mw._append_assistant_message()
    fresh.start_streaming_anim()
    fresh.append_text(phrase)
    fresh.finish_streaming()

    def metrics(card):
        qtbot.waitUntil(lambda: bool(card.viewer and card.viewer._is_js_ready))
        view = card.viewer
        js = view._run_js_sync
        result = []

        def read():
            value = js("""(() => {
                const p = document.querySelector('#content-placeholder p');
                if (!p || !p.textContent.includes('Aa0123456789')) return null;
                // 测这一串字的墨盒。Servo 对段落 Range 返回的宽度有时包含整行。
                const probe = document.createElement('span');
                probe.style.cssText = 'position:absolute;white-space:nowrap;pointer-events:none';
                probe.textContent = '正文宽度测量 Aa0123456789';
                p.appendChild(probe);
                const r = probe.getBoundingClientRect(), s = getComputedStyle(p);
                probe.remove();
                return [parseFloat(s.fontSize), r.width, r.height, innerWidth, devicePixelRatio];
            })()""")
            if value and value[1] > 0:
                result[:] = value
                return True
            return False

        qtbot.waitUntil(read, timeout=10000)
        print(
            "FONT", result, view.width(), view.devicePixelRatioF(), view.zoomFactor(), type(view).__name__, flush=True
        )
        assert result[0] == scale_font_size(14)
        assert abs(result[3] - view.width()) <= 2
        assert abs(result[4] - view.devicePixelRatioF()) <= 0.01
        return result[:3]

    baseline = metrics(fresh)
    messages = [{"role": "user", "content": "测量"}, {"role": "assistant", "content": phrase, "model_name": "test"}]
    sid = _seed_history(mw, messages, "字号回归")
    mw._switch_to_session_by_id(sid)
    qtbot.waitUntil(lambda: bool(len(mw._batch_cards) > 1 and mw._batch_cards[1]))
    card = mw._batch_cards[1][0]
    assert metrics(card) == pytest.approx(baseline, abs=1)
    filler = mw._append_assistant_message()
    filler.start_streaming_anim()
    filler.append_text("用于滚动的正文。\n\n" * 65)
    filler.finish_streaming()
    viewer = card.viewer
    bar = mw.chat_scroll_area.verticalScrollBar()
    qtbot.waitUntil(lambda: bar.maximum() > 150)
    before_scroll = metrics(card)
    bar.setValue(bar.maximum() // 2)
    start = bar.value()
    pos = QPointF(30, 40)

    def wheel(modifiers):
        QApplication.sendEvent(
            viewer, QWheelEvent(pos, pos, QPoint(0, 26), QPoint(), Qt.NoButton, modifiers, Qt.ScrollUpdate, False)
        )

    wheel(Qt.NoModifier)
    qtbot.waitUntil(lambda: bar.value() < start)
    after_scroll = bar.value()
    wheel(Qt.ControlModifier)
    QApplication.sendEvent(viewer, QNativeGestureEvent(Qt.ZoomNativeGesture, pos, pos, pos, 0.6, 0, 0))
    assert bar.value() == after_scroll
    assert viewer.zoomFactor() == pytest.approx(1)
    assert metrics(card) == pytest.approx(before_scroll, abs=1)
