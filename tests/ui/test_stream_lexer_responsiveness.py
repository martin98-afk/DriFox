"""真实消息卡接收代码分片时，Qt 仍可处理其他事件。"""

from threading import Event, current_thread, main_thread

import pytest
from PyQt5.QtCore import QTimer

from plugins.qt_frontend.widgets import card_render_core as core
from tests.ui.test_history_first_paint import _reset_to_empty_session


@pytest.mark.ui
def test_lexer_initialization_leaves_ui_responsive(ui_app, qtbot, monkeypatch):
    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(chat)
    started, release = Event(), Event()
    threads = []
    load = core.get_lexer_by_name

    def slow_load(name, **kwargs):
        if name == "python":
            threads.append(current_thread())
            started.set()
            if current_thread() is not main_thread():
                assert release.wait(5)
        return load(name, **kwargs)

    monkeypatch.setattr(core, "_LEXER_CACHE", {})
    monkeypatch.setattr(core, "_lexer_warmup", None)
    monkeypatch.setattr(core, "_lexer_warmup_guard", None)
    monkeypatch.setattr(core, "get_lexer_by_name", slow_load)
    try:
        card = chat._append_assistant_message()
        card.start_streaming_anim()
        card.append_text("这是一个例子。\n\n")
        qtbot.waitUntil(lambda: bool(card.viewer and card.viewer._is_js_ready and card.viewer._v2_last), timeout=15000)
        viewer = card.viewer
        card.append_text("```pyth")
        assert not started.is_set()
        card.append_text("on\nprint(12")
        qtbot.waitUntil(started.is_set)
        assert len(threads) == 1 and threads[0] is not main_thread()

        def append_remainder():
            card.append_text("345)\n```\n\n**末段**")
            release.set()

        QTimer.singleShot(0, append_remainder)
        qtbot.waitUntil(release.is_set)
        qtbot.waitUntil(lambda: viewer._stream_lexer_job is None)
        # 短代码块在流式期间也可能直接渲染成正式节点。
        qtbot.waitUntil(
            lambda: "12345" in viewer._v2_live_sent or any("12345" in row.html for row in viewer._v2_last.content),
            timeout=5000,
        )
        assert card.get_plain_text().count("print(12345)") == 1
        card.finish_streaming()
        qtbot.waitUntil(lambda: not viewer._final_render_pending and viewer._v2_last is not None, timeout=10000)
        html = "".join(row.html for row in viewer._v2_last.content)
        assert html.count("12345") == 1 and "<strong>末段</strong>" in html
        assert len(threads) == 1
    finally:
        release.set()
        _reset_to_empty_session(chat)
