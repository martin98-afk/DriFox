"""长回复收尾应释放 GUI 线程，排版完成后仍保留全部正文。"""

import pytest


@pytest.mark.ui
def test_long_reply_final_patch_after_cleanup(ui_app, qtbot):
    from tests.ui.test_history_first_paint import _reset_to_empty_session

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
        assert viewer.__dict__.get("_history_text_job") is not None
        qtbot.waitUntil(lambda: not viewer._final_render_pending, timeout=10000)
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
