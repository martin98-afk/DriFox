# -*- coding: utf-8 -*-
"""会话通知回归：提问、授权、前后台完成各提醒一次，失败时不发完成通知。"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.ui


class _DummyExecutor:
    def take_stopped_worker(self):
        return None

    def finalize_stopped_worker(self, worker, timeout_ms=None):
        return []


class _FakeEngine:
    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.callbacks: dict = {}
        self.sent: list = []
        self._streaming = False
        self.agent = ""

    @property
    def is_streaming(self) -> bool:
        return self._streaming

    def set_callback(self, name, cb):
        self.callbacks[name] = cb

    def clear_callbacks(self):
        self.callbacks.clear()

    def send_message(self, text, **kwargs):
        if self._streaming:
            return False
        self.sent.append((text, dict(kwargs)))
        self._streaming = True
        self.emit("stream_started")
        return True

    def stop(self, timeout_ms=None):
        self._streaming = False
        return []

    def cleanup(self):
        self._streaming = False

    def cleanup_worker(self):
        return None

    def get_current_worker(self):
        return None

    def cancel_streaming(self):
        self._streaming = False

    def finalize_stop(self, timeout_ms=None):
        self._streaming = False
        return []

    def get_last_cache_stats(self):
        return None

    def set_streaming(self, value):
        return None

    def _invalidate_session_system_prompt_cache(self):
        return None

    @property
    def conversation_executor(self):
        return _DummyExecutor()

    def set_current_agent(self, name):
        self.agent = name

    def switch_agent(self, name):
        self.agent = name

    def approve_tool_permission(self, *a, **k):
        return None

    def deny_tool_permission(self, *a, **k):
        return None

    def provide_question_answer(self, answer):
        return None

    def get_context_usage(self):
        return (0, 0)

    def get_context_usage_snapshot(self, *a, **k):
        return {}

    def emit(self, name, *args):
        if name in ("stream_finished", "error"):
            self._streaming = False
        cb = self.callbacks.get(name)
        if cb is not None:
            return cb(*args)
        return None


def test_focus_uses_visible_tab_host(ui_app, qtbot, monkeypatch):
    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    assert chat.window() is ui_app["tm"] and chat.window().isVisible()
    assert chat.homepage is ui_app["tm"]
    # 临时挂一个不可见来源，焦点判断仍要使用 Qt 实际顶层窗口。
    from PyQt5.QtWidgets import QWidget

    hidden = QWidget()
    qtbot.addWidget(hidden)
    monkeypatch.setattr(chat, "homepage", hidden)
    assert not hidden.isVisible()
    monkeypatch.setattr(chat, "_is_window_in_foreground_native", lambda window: window is ui_app["tm"])
    monkeypatch.setattr(chat.cfg.llm_notify_skip_focused, "value", True)
    assert not chat._should_show_inactive_notification()
    chat.cfg.llm_notify_skip_focused.value = False
    assert chat._should_show_inactive_notification()


@pytest.fixture
def notification_sessions(ui_app, qtbot, monkeypatch):
    """单独创建测试会话，保留 session 级窗口的原有引擎和订阅。"""
    mw = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)
    backend = mw.backend
    previous = mw.session_manager.get_current_session()
    engines: dict[str, _FakeEngine] = {}

    def factory(session):
        eng = _FakeEngine(session.session_id)
        engines[session.session_id] = eng
        return eng

    sa = backend.create_session(trigger_hook=False)
    sb = backend.create_detached_session()
    try:
        with monkeypatch.context() as patch:
            from plugins.session_backend.services.clients import by_scope

            patch.setattr(by_scope(mw._window_id).backend, "_session_engine_factory", factory)
            yield mw, sa, sb, engines
    finally:
        backend.forget_session(sb.session_id)
        backend.forget_session(sa.session_id)
        if previous is not None:
            backend.switch_session(mw.session_manager.get_all_sessions().index(previous))
            mw._display_current_session()


def test_continuous_interactions_keep_the_active_card(notification_sessions, qtbot, monkeypatch, ui_capture):
    """点击上一张卡时引擎立刻要求第二次确认，之后再询问，期间输入框不能盖住新卡。"""
    mw, session, _, engines = notification_sessions
    sid = session.session_id
    monkeypatch.setattr(mw, "_notify_if_inactive", lambda *args, **kwargs: None)
    mw._display_current_session()
    qtbot.waitUntil(lambda: mw.backend.selected_session_id == sid)
    mw._session_switched = False
    assert mw.backend.send_message_to_engine("连续交互")
    engine = engines[sid]
    decisions = []

    def advance(call_id, decision, *_args):
        decisions.append((call_id, decision))
        if len(decisions) == 1:
            engine.emit("permission_approval_requested", "read", "read", {"path": "second.txt"})
        else:
            engine.emit("question_asked", "question", [{"question": "继续吗？", "options": ["是", "否"]}], {})
        return True

    monkeypatch.setattr(engine, "decide_tool_permission", advance, raising=False)
    engine.emit("permission_approval_requested", "read", "read", {"path": "first.txt"})
    for path in ("first.txt", "second.txt"):
        qtbot.waitUntil(lambda: (mw._pending_permission_tool or {}).get("arguments") == {"path": path})
        card = mw._permission_floating_widget
        qtbot.waitUntil(lambda: card.isVisible() and card.height() > 0)
        assert not mw._bottom_input_container.isVisible()
        assert mw.backend.session_snapshot(sid)["pending"]["arguments"] == {"path": path}
        if path == "second.txt":
            ui_capture(mw, "next-approval")
        card._deny_btn.click()
    qtbot.waitUntil(lambda: mw._question_tool_call_id == "question")
    qtbot.waitUntil(lambda: mw._question_floating_widget.isVisible() and mw._question_floating_widget.height() > 0)
    ui_capture(mw, "next-question")
    assert decisions == [("read", "deny"), ("read", "deny")]
    assert not mw._bottom_input_container.isVisible()
    assert mw.backend.session_snapshot(sid)["pending"]["call_id"] == "question"
    from PyQt5.QtCore import Qt

    question = mw._question_floating_widget
    qtbot.mouseClick(question._option_widgets[0], Qt.MouseButton.LeftButton)
    question._next_btn.click()
    qtbot.waitUntil(lambda: mw._bottom_input_container.isVisible())
    assert mw.backend.session_snapshot(sid)["pending"] is None
    engine.emit("stream_finished", "完成")
    qtbot.waitUntil(lambda: not mw.backend.session_snapshot(sid)["running"])


@pytest.mark.parametrize("kind", ["permission", "question"])
@pytest.mark.parametrize("outcome", ["finished", "error", "external"])
def test_card_close_tracks_engine_state(notification_sessions, qtbot, monkeypatch, kind, outcome):
    """同步结束不应恢复生成中，其他客户端回答后也不能留在等待状态。"""
    from PyQt5.QtCore import Qt

    mw, session, _, engines = notification_sessions
    sid = session.session_id
    monkeypatch.setattr(mw, "_notify_if_inactive", lambda *args, **kwargs: None)
    mw._display_current_session()
    qtbot.waitUntil(lambda: mw.backend.selected_session_id == sid)
    mw._session_switched = False
    assert mw.backend.send_message_to_engine("最后一次交互")
    engine = engines[sid]

    def finish(*args):
        if outcome == "finished":
            messages = [{"role": "user", "content": "最后一次交互"}, {"role": "assistant", "content": "完成"}]
            engine.emit("messages_updated", messages)
            engine.emit("stream_finished", "完成")
        elif outcome == "error":
            engine.emit("error", "测试失败")
        return True

    if kind == "permission":
        monkeypatch.setattr(engine, "decide_tool_permission", finish, raising=False)
        engine.emit("permission_approval_requested", "read", "read", {"path": "last.txt"})
        qtbot.waitUntil(lambda: mw._pending_permission_id == "read")
        if outcome == "external":
            assert mw.backend.decide_tool_permission("read", "deny", session_id=sid)
        else:
            mw._permission_floating_widget._deny_btn.click()
    else:
        monkeypatch.setattr(engine, "provide_question_answer", finish)
        engine.emit("question_asked", "ask", [{"question": "完成吗？", "options": ["是", "否"]}], {})
        qtbot.waitUntil(lambda: mw._question_tool_call_id == "ask")
        question = mw._question_floating_widget
        qtbot.waitUntil(lambda: question.isVisible() and question.height() > 0)
        if outcome == "external":
            assert mw.backend.provide_question_answer("是", session_id=sid, call_id="ask")
        else:
            qtbot.mouseClick(question._option_widgets[0], Qt.MouseButton.LeftButton)
            question._next_btn.click()
    qtbot.waitUntil(lambda: mw._bottom_input_container.isVisible())
    qtbot.wait(120)
    snapshot = mw.backend.session_snapshot(sid)
    assert snapshot["pending"] is None
    assert snapshot["running"] is (outcome == "external")
    assert mw._ai_state == {"finished": "idle", "error": "error", "external": "streaming"}[outcome]
    if outcome == "external":
        engine.emit("stream_finished", "完成")


def test_notification_counts(notification_sessions, qtbot, monkeypatch):
    from plugins.session_events import events as ev
    from plugins.session_backend.core.conversation.service import ConversationService

    mw, sa, sb, engines = notification_sessions
    backend = mw.backend
    svc = ConversationService.get_instance()
    calls: list = []
    monkeypatch.setattr(mw, "_notify_if_inactive", lambda title, message, **kw: calls.append((title, message, kw)))
    monkeypatch.setattr(mw.cfg.llm_notify_enabled, "value", True)

    sid_a = sa.session_id
    sa.messages = [{"role": "user", "content": "问题 A"}, {"role": "assistant", "content": "回答 A"}]
    mw.history_manager.save_session(messages=sa.messages, title="探针A", session_id=sid_a, project="UI测试项目")
    mw.history_manager.flush()
    mw._display_current_session()
    qtbot.wait(80)
    assert backend.selected_session_id == sid_a

    def start_round(text):
        # 测试直调 backend，补上 _on_send_clicked 接受新消息时的切换标志复位。
        mw._session_switched = False
        assert backend.send_message_to_engine(text) is True
        sa.messages.append({"role": "user", "content": text})
        return engines[sid_a]

    # 1) permission
    eng = start_round("hi-perm")
    calls.clear()
    eng.emit("permission_approval_requested", "call-1", "bash", {"cmd": "ls"})
    qtbot.wait(120)
    perm_calls = list(calls)
    assert [title for title, _, _ in perm_calls] == ["需要授权"]
    svc.publish(sid_a, ev.PERMISSION_DECIDED, {"call_id": "call-1", "approved": True})
    qtbot.wait(80)

    # 2) question
    calls.clear()
    eng.emit("question_asked", "call-2", [{"question": "Q?"}], {})
    qtbot.wait(120)
    q_calls = list(calls)
    assert q_calls == [("需要回答问题", "Q?", {})]
    svc.publish(sid_a, ev.QUESTION_ANSWERED, {"answer": "A"})
    qtbot.wait(80)

    # 3) stream_finished
    calls.clear()
    eng.emit("messages_updated", [*sa.messages, {"role": "assistant", "content": "done"}])
    eng.emit("stream_finished", "done")
    qtbot.wait(200)
    fin_calls = list(calls)
    assert len(fin_calls) == 1
    assert fin_calls[0][1:] == ("done", {"reply_session_id": sid_a})

    # 后台会话成功后应提醒一次，通知归属后台会话，不得读取当前会话的标题或正文。
    calls.clear()
    sb.set_topic_summary("后台会话")
    sid_b = sb.session_id
    assert backend.send_to_session(sid_b, "hi-background", session=sb)
    bg = engines[sid_b]
    bg.emit("messages_updated", [{"role": "user", "content": "hi-background"}, {"role": "assistant", "content": "B!"}])
    bg.emit("stream_finished", "B!")
    qtbot.wait(200)
    assert backend.selected_session_id == sid_a
    assert calls == [("后台会话", "B!", {"reply_session_id": sid_b})]

    # 4) error
    eng2 = start_round("hi-err")
    calls.clear()
    eng2.emit("error", "boom")
    qtbot.wait(200)
    assert calls == []
