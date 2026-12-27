"""真实网页检查混排消息的渲染顺序和线程边界。"""

from threading import current_thread, main_thread

import pytest

from plugins.qt_frontend.widgets import card_viewers
from tests.ui.test_history_first_paint import _make_messages, _reset_to_empty_session, _seed_history


@pytest.mark.ui
def test_history_renders_text_together_around_reasoning(ui_app, qtbot, monkeypatch):
    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(chat)
    threads = []
    original = card_viewers.render_block

    def track(block, *args, **kwargs):
        threads.append((block.get("type"), current_thread() is main_thread()))
        return original(block, *args, **kwargs)

    monkeypatch.setattr(card_viewers, "render_block", track)
    try:
        messages = _make_messages(1, False)
        messages[1]["content"] = "准备混排正文"
        sid = _seed_history(chat, messages, "mixed-markdown")
        chat._switch_to_session_by_id(sid)
        qtbot.waitUntil(lambda: bool(chat._batch_cards and chat._batch_cards[-1]))
        card = chat._batch_cards[-1][-1]
        qtbot.waitUntil(lambda: bool(card.viewer and getattr(card.viewer, "_is_js_ready", False)), timeout=15000)
        viewer = card.viewer
        assert viewer._is_history
        body = "逐段验证中文内容与换行。\n\n" * 550
        assert 6000 < len(body) < 12000
        card.set_content(
            [
                {"type": "text", "text": body + "**甲段完成**"},
                {"type": "reasoning", "content": "检查两个版本"},
                {"type": "text", "text": body + "**乙段完成**"},
            ]
        )
        qtbot.waitUntil(
            lambda: bool(
                viewer._run_js_sync(
                    """Array.from(document.querySelectorAll('strong')).map(el=>el.textContent)
                   .filter(text=>text.endsWith('段完成')).join(',') === '甲段完成,乙段完成'"""
                )
            ),
            timeout=15000,
        )
        assert threads == [("text", False), ("text", False)]
        assert not viewer.__dict__.get("_history_text_failed")
    finally:
        _reset_to_empty_session(chat)
