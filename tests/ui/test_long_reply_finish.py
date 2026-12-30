"""长回复收尾应释放 GUI 线程，排版完成后仍保留全部正文。"""

import pytest


@pytest.mark.ui
def test_entry_fade_finishes_when_servo_reports_full_height(ui_app, qtbot, monkeypatch):
    from benchmarks.bench_scene_fluency import _long_md
    from plugins.qt_frontend.utils.design_tokens import Animations, fade_in_widget
    from tests.ui.test_history_first_paint import _reset_to_empty_session

    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(chat)
    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: True))
    try:
        card = chat._append_assistant_message()
        card.ensure_rendered()
        if card.graphicsEffect() is None:
            fade_in_widget(card)
        # 延长测试里的淡入，避免把 Servo 首次加载慢于动画时长误判为通过。
        anim = card._fade_anim
        anim.setDuration(30000)
        card.append_text(_long_md(48000))
        card.finish_streaming()
        qtbot.waitUntil(lambda: card.height() > 10000 and card.isVisible(), timeout=10000)
        assert card.graphicsEffect() is None and card._fade_anim is None
        qtbot.waitUntil(lambda: bool(card.viewer._v2_last), timeout=10000)
        assert not chat.chat_scroll_area.viewport().grab().isNull()
    finally:
        _reset_to_empty_session(chat)


@pytest.mark.ui
def test_long_reply_final_patch_after_cleanup(ui_app, qtbot, monkeypatch):
    from threading import current_thread, main_thread

    from plugins.qt_frontend.widgets import card_viewers
    from tests.ui.test_history_first_paint import _reset_to_empty_session

    background = []
    render = card_viewers.render_block

    def track(block, *args, **kwargs):
        if "结束标记" in block.get("text", ""):
            background.append(current_thread() is not main_thread())
        return render(block, *args, **kwargs)

    monkeypatch.setattr(card_viewers, "render_block", track)

    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(chat)
    try:
        card = chat._append_assistant_message()
        card.start_streaming_anim()
        card.append_text("开头段落。\n\n")
        qtbot.waitUntil(lambda: bool(card.viewer and card.viewer._is_js_ready and card.viewer._v2_last))
        card.append_text("流式正文内容，包含中文和 English。\n\n" * 650 + "**结束标记**")
        card.finish_streaming()
        viewer = card.viewer
        # 清缓存和更新页脚先返回事件循环，之后才启动耗时的 Markdown 工作线程。
        assert viewer._final_render_pending and viewer._history_text_timer.isActive()
        assert viewer.__dict__.get("_history_text_job") is None
        qtbot.waitUntil(lambda: not viewer._final_render_pending, timeout=10000)
        assert background == [True]
        qtbot.waitUntil(
            lambda: bool(
                viewer._run_js_sync(
                    """(() => {
                    const el = document.getElementById("content-placeholder");
                    return el.querySelector("strong")?.textContent === "结束标记"
                        && el.textContent.split("流式正文内容").length === 651;
                })()"""
                )
            ),
            timeout=10000,
        )
    finally:
        _reset_to_empty_session(chat)
