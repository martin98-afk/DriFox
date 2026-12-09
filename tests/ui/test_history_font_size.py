import pytest


@pytest.mark.ui
def test_history_body_uses_same_font_and_viewport_as_new_reply(ui_app, qtbot):
    from app.utils.design_tokens import scale_font_size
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
                const range = document.createRange(); range.selectNodeContents(p);
                const r = range.getBoundingClientRect(), s = getComputedStyle(p);
                return [parseFloat(s.fontSize), r.width, r.height, innerWidth, devicePixelRatio];
            })()""")
            if value and value[1] > 0:
                result[:] = value
                return True
            return False
        qtbot.waitUntil(read, timeout=10000)
        print("FONT", result, view.width(), view.devicePixelRatioF(), view.zoomFactor(), type(view).__name__, flush=True)
        assert result[0] == scale_font_size(14)
        assert abs(result[3] - view.width()) <= 2
        assert abs(result[4] - view.devicePixelRatioF()) <= 0.01
        return result[:3]

    baseline = metrics(fresh)
    messages = [{"role": "user", "content": "测量"}, {"role": "assistant", "content": phrase, "model_name": "test"}]
    sid = _seed_history(mw, messages, "字号回归")
    mw._switch_to_session_by_id(sid)
    qtbot.waitUntil(lambda: bool(len(mw._batch_cards) > 1 and mw._batch_cards[1]))
    assert metrics(mw._batch_cards[1][0]) == pytest.approx(baseline, abs=1)
