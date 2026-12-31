"""真实网页检查混排消息的渲染顺序和线程边界。"""

from base64 import b64decode
from threading import Event, current_thread, main_thread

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


@pytest.mark.ui
def test_recycled_viewer_releases_tool_transition(ui_app, qtbot):
    """复用时中止旧卡的工具折叠，新的纯正文无需等旧定时器才能上报高度。"""
    from plugins.qt_frontend.widgets.card_render_core import _RESET_CONTENT_FOR_REUSE_JS

    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(chat)
    try:
        card = chat._append_assistant_message()
        card.start_streaming_anim()
        card.append_text("一段普通回复。")
        qtbot.waitUntil(lambda: bool(card.viewer and card.viewer._is_js_ready and card.viewer._v2_last))
        js = card.viewer._run_js_sync
        assert js(
            """(() => {
                const section = document.getElementById('tool-section');
                section.style.display = 'block';
                document.getElementById('tool-content').textContent = '运行记录';
                _beginToolSectionTransition();
                if (!toolSectionTransitionActive) return false;
                window._animEnqueue(() => {}, 220);
                window._animEnqueue(() => _beginToolSectionTransition(), 220);
                if (!window._animQ.items.length) return false;
            """
            + _RESET_CONTENT_FOR_REUSE_JS
            + """
                if (toolSectionTransitionActive || window._animQ.running || window._animQ.items.length) return false;
                _beginToolSectionTransition();
                return !toolSectionTransitionActive && section.style.display === 'none';
            })()"""
        )
    finally:
        _reset_to_empty_session(chat)


@pytest.mark.ui
@pytest.mark.parametrize("history", [True, False], ids=["history", "finish"])
def test_short_code_leaves_event_loop_free(ui_app, qtbot, monkeypatch, history):
    """后台高亮故意等待一次 Qt 事件，回执之后核对代码、复制数据和最后一段。"""
    from PyQt5.QtCore import QTimer

    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(chat)
    started, release = Event(), Event()
    render = card_viewers.render_block
    code = "for i in range(3):\n    print(i < 2, '结果')"
    text = f"```python\n{code}\n```\n\n**代码已完成**"

    def wait_for_event(block, *args, **kwargs):
        if "代码已完成" in block.get("text", "") and current_thread() is not main_thread():
            started.set()
            assert release.wait(5)
        return render(block, *args, **kwargs)

    monkeypatch.setattr(card_viewers, "render_block", wait_for_event)
    try:
        if history:
            messages = _make_messages(1, False)
            messages[1]["content"] = text
            chat._switch_to_session_by_id(_seed_history(chat, messages, "short-code"))
            qtbot.waitUntil(started.is_set, timeout=15000)
            card = chat._batch_cards[-1][-1]
        else:
            card = chat._append_assistant_message()
            card.start_streaming_anim()
            card.append_text("即将给出代码。\n\n")
            qtbot.waitUntil(lambda: bool(card.viewer and card.viewer._is_js_ready and card.viewer._v2_last))
            card.append_text(text)
            card.finish_streaming()
            qtbot.waitUntil(started.is_set, timeout=15000)
        viewer = card.viewer
        assert viewer.__dict__.get("_history_text_job")
        QTimer.singleShot(0, release.set)
        qtbot.waitUntil(lambda: release.is_set() and not viewer.__dict__.get("_history_text_job"))
        assert not viewer.__dict__.get("_history_text_failed")
        js = viewer._run_js_sync
        qtbot.waitUntil(
            lambda: bool(
                js("""document.querySelector('.dfx-code-bar') &&
                   document.querySelector('strong')?.textContent === '代码已完成'""")
            ),
            timeout=10000,
        )
        assert b64decode(js("document.querySelector('.dfx-code-bar').dataset.copy")).decode().rstrip("\n") == code
    finally:
        release.set()
        _reset_to_empty_session(chat)
