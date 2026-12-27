# -*- coding: utf-8 -*-
"""会话级提问生命周期：后台会话提问也进服务事件，并可按会话提交答案。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from plugins.conversation_engine.core.conversation import events as ev
from plugins.conversation_engine.core.conversation.backend import ChatBackend
from plugins.conversation_engine.core.conversation.chat_session import ChatSession, SessionManager
from plugins.conversation_engine.core.conversation.service import ConversationService


class _FakeEngine:
    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.callbacks: dict = {}
        self.question_answers: list = []
        self._streaming = False

    @property
    def is_streaming(self) -> bool:
        return self._streaming

    def set_callback(self, name, cb):
        self.callbacks[name] = cb

    def clear_callbacks(self):
        self.callbacks.clear()

    def send_message(self, text, **kwargs):
        self._streaming = True
        self.emit("stream_started")
        return True

    def stop(self, timeout_ms=None):
        self._streaming = False
        return []

    def cancel_streaming(self):
        self._streaming = False

    def cleanup(self):
        self._streaming = False

    def provide_question_answer(self, answer):
        self.question_answers.append(answer)

    def emit(self, name, *args):
        if name in ("stream_finished", "error"):
            self._streaming = False
        cb = self.callbacks.get(name)
        if cb is not None:
            return cb(*args)
        return None


@pytest.fixture(autouse=True)
def _fresh_service():
    ConversationService.reset_instance()
    yield
    ConversationService.reset_instance()


def _make_backend():
    backend = ChatBackend(window_id="win-ui")
    sm = SessionManager()
    backend._session_manager = sm
    session_a = sm.create_new_session()
    session_a.session_id = "sess-a"
    session_a.name = "会话A"
    session_b = ChatSession(name="会话B")
    session_b.session_id = "sess-b"
    sm.sessions.append(session_b)
    engines: dict = {}

    def _factory(session):
        eng = _FakeEngine(session.session_id)
        engines[session.session_id] = eng
        return eng

    backend._session_engine_factory = _factory
    svc = backend.bind_service()
    return backend, svc, session_a, session_b, engines


def test_service_broadcasts_question_lifecycle_for_all_sessions(qapp):
    _backend, svc, _sa, _sb, _engines = _make_backend()
    seen = []
    listener = lambda sid, event, data: seen.append((sid, event, dict(data)))
    svc.add_question_listener(listener)
    try:
        svc.publish("sess-bg", ev.QUESTION_REQUESTED, {"call_id": "q-1", "questions": [{"question": "继续吗"}]})
        assert seen[-1][0] == "sess-bg" and seen[-1][1] == "asked"
        assert seen[-1][2]["call_id"] == "q-1"
        assert isinstance(seen[-1][2]["since"], float)

        svc.publish("sess-bg", ev.QUESTION_ANSWERED, {"answer": "好"})
        assert seen[-1][1] == "closed" and seen[-1][2]["reason"] == "answered"

        svc.publish("sess-stop", ev.QUESTION_REQUESTED, {"call_id": "q-2", "questions": []})
        assert seen[-1][1] == "asked"
        svc.publish("sess-stop", ev.RUN_STOPPED, {"request_id": ""})
        assert seen[-1][1] == "closed" and seen[-1][2]["reason"] == "stopped"

        svc.publish("sess-forget", ev.QUESTION_REQUESTED, {"call_id": "q-3", "questions": []})
        svc.forget_session("sess-forget")
        assert seen[-1][1] == "closed" and seen[-1][2]["reason"] == "forgotten"
    finally:
        svc.remove_question_listener(listener)


def test_backend_forwards_background_question_and_routes_answer(qapp):
    backend, svc, sa, sb, engines = _make_backend()
    backend.bind_ui_session("sess-a", sa)
    backend.ensure_session_runner("sess-b", sb)
    assert "sess-a" in engines and "sess-b" in engines

    seen = []
    backend.service_question_event.connect(lambda sid, payload: seen.append((sid, dict(payload))))

    # 后台会话（非 UI 绑定会话）提问：不发 UI 回调，但服务事件必须转到窗口
    engines["sess-b"].emit("question_asked", "call-b", [{"question": "后台继续吗"}], {})
    assert seen, "后台会话提问未转发 service_question_event"
    sid, payload = seen[-1]
    assert sid == "sess-b" and payload["event"] == "asked"
    assert payload["call_id"] == "call-b"
    assert payload["questions"] == [{"question": "后台继续吗"}]
    assert isinstance(payload["since"], float)

    # 超时代答按会话定向提交：只进 sess-b 的引擎，并发布 QUESTION_ANSWERED
    assert backend.provide_question_answer("跳过文本", session_id="sess-b") is True
    assert engines["sess-b"].question_answers == ["跳过文本"]
    assert engines["sess-a"].question_answers == []
    assert seen[-1][0] == "sess-b" and seen[-1][1]["event"] == "closed"
    assert seen[-1][1]["reason"] == "answered"

    # 不属于本 backend 的会话事件不转发
    count = len(seen)
    svc.publish("other-session", ev.QUESTION_REQUESTED, {"call_id": "x", "questions": []})
    assert len(seen) == count


def test_window_bridges_background_question_to_question_control(qapp):
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    bg_since = 1234.5
    backend = SimpleNamespace(
        _ui_session_id="sess-a",
        answers=[],
        _session_by_id=lambda sid: None,
        session_snapshot=lambda sid: {
            "pending": {
                "type": "question_requested",
                "call_id": "q-bg",
                "questions": [{"question": "后台继续吗"}],
                "since": bg_since,
            }
        }
        if sid == "sess-bg"
        else {},
    )

    def _provide_answer(text, session_id=""):
        backend.answers.append((text, session_id))
        return True

    backend.provide_question_answer = _provide_answer
    win = SimpleNamespace(
        _window_id="w1",
        backend=backend,
        _current_session_id="sess-a",
        session_manager=None,
        _question_listeners=[],
        _is_destroyed=False,
    )
    for name in (
        "_publish_request_activity",
        "_question_session_id",
        "_find_session_for_activity",
        "_pending_question_since",
        "_pending_question_snapshot",
        "_on_service_question_lifecycle",
        "_notify_question_event",
        "question_control_snapshot",
        "question_control_answer",
    ):
        setattr(win, name, getattr(OpenAIChatToolWindow, name).__get__(win))

    seen = []
    win._question_listeners.append(lambda event, payload: seen.append((event, dict(payload))))

    win._on_service_question_lifecycle(
        "sess-bg",
        {"event": "asked", "call_id": "q-bg", "questions": [{"question": "后台继续吗"}], "since": bg_since},
    )
    assert seen[-1][0] == "asked"
    payload = seen[-1][1]
    assert payload["session_id"] == "sess-bg"
    assert payload["tool_call_id"] == "q-bg"
    assert payload["asked_at"] == bg_since

    # 后台会话快照取自服务挂起载荷
    snap = win.question_control_snapshot("sess-bg")
    assert snap["tool_call_id"] == "q-bg"
    assert snap["questions"] == [{"question": "后台继续吗"}]
    assert snap["answers"] == {}

    # 按会话提交答案 → backend 会话级提交
    assert win.question_control_answer("跳过", session_id="sess-bg") is True
    assert backend.answers == [("跳过", "sess-bg")]

    win._on_service_question_lifecycle("sess-bg", {"event": "closed", "call_id": "q-bg", "reason": "answered"})
    assert seen[-1][0] == "closed"
    assert seen[-1][1]["session_id"] == "sess-bg"
