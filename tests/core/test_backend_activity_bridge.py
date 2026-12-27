# -*- coding: utf-8 -*-
"""ChatBackend → ConversationService 事件桥。

真实引擎回调（set_callback 注册的那条链）必须把会话运行态同步进统一服务：
活动表（running / waiting_answer / error）+ 该会话的订阅者事件流。
"""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from plugins.conversation_engine.core.conversation import activity_feed, events as ev
from plugins.conversation_engine.core.conversation.activity import ActivityState
from plugins.conversation_engine.core.conversation.backend import ChatBackend
from plugins.conversation_engine.core.conversation.chat_session import ChatSession, SessionManager
from plugins.conversation_engine.core.conversation.service import ConversationService


@pytest.fixture(autouse=True)
def _fresh_service():
    ConversationService.reset_instance()
    yield
    ConversationService.reset_instance()


def _make_backend():
    """带单个当前会话的最小 ChatBackend（不跑 initialize）。"""
    backend = ChatBackend(window_id="win-bridge")
    sm = SessionManager()
    backend._session_manager = sm
    session = sm.create_new_session()
    session.session_id = "sess-bridge"
    backend.set_callback("stream_started", lambda: None)
    return backend, session


def _fire(backend, name, *args):
    """触发 set_callback 链上的回调（未建引擎时落在 _pending_engine_callbacks）。"""
    if name not in backend._pending_engine_callbacks:
        backend.set_callback(name, lambda *a, **k: None)
    return backend._pending_engine_callbacks[name](*args)


def test_stream_started_marks_session_running(qapp):
    backend, session = _make_backend()
    svc = ConversationService.get_instance()
    _fire(backend, "stream_started")
    row = svc.activity(session.session_id)
    assert row is not None and row.state is ActivityState.RUNNING
    assert row.title == session.name


def test_stream_finished_clears_activity(qapp):
    backend, session = _make_backend()
    svc = ConversationService.get_instance()
    _fire(backend, "stream_started")
    _fire(backend, "stream_finished", "done")
    assert svc.activity(session.session_id) is None
    assert svc.list_active() == []


def test_error_keeps_error_state(qapp):
    backend, session = _make_backend()
    svc = ConversationService.get_instance()
    _fire(backend, "stream_started")
    _fire(backend, "error", "boom")
    row = svc.activity(session.session_id)
    assert row is not None and row.state is ActivityState.ERROR and row.error == "boom"


def test_permission_request_waits_and_decision_resumes(qapp):
    backend, session = _make_backend()
    svc = ConversationService.get_instance()
    _fire(backend, "stream_started")
    _fire(backend, "permission_approval_requested", "call-1", "bash", {"cmd": "ls"})
    assert svc.activity(session.session_id).state is ActivityState.WAITING_ANSWER
    backend._chat_engine = MagicMock()
    assert backend.approve_tool_permission("call-1") is True
    assert svc.activity(session.session_id).state is ActivityState.RUNNING


def test_question_waits_and_answer_resumes(qapp):
    backend, session = _make_backend()
    svc = ConversationService.get_instance()
    _fire(backend, "stream_started")
    _fire(backend, "question_asked", "call-2", [{"question": "继续吗？"}], {})
    assert svc.activity(session.session_id).state is ActivityState.WAITING_ANSWER
    backend._chat_engine = MagicMock()
    backend.provide_question_answer("继续")
    assert svc.activity(session.session_id).state is ActivityState.RUNNING


def test_subscriber_receives_bridged_events_with_seq(qapp):
    backend, session = _make_backend()
    svc = ConversationService.get_instance()
    got = []
    svc.subscribe(session.session_id, lambda sid, e: got.append((e["type"], e["seq"])))
    _fire(backend, "stream_started")
    _fire(backend, "content_received", "hello")
    _fire(backend, "stream_finished", "hello")
    types = [t for t, _ in got]
    seqs = [s for _, s in got]
    assert types[:2] == [ev.STREAM_STARTED, ev.STREAM_CHUNK]
    assert types[-1] == ev.RUN_FINISHED
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)


class _FakeEngine:
    """最小会话引擎：记录发送与回调，emit 驱动真实回调链。"""

    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.callbacks: dict = {}
        self.sent: list = []
        self._streaming = False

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

    def cancel_streaming(self):
        self._streaming = False

    def cleanup(self):
        self._streaming = False

    def emit(self, name, *args):
        if name in ("stream_finished", "error"):
            self._streaming = False
        cb = self.callbacks.get(name)
        if cb is not None:
            return cb(*args)
        return None


def _make_multi_backend():
    backend = ChatBackend(window_id="win-bridge")
    sm = SessionManager()
    backend._session_manager = sm
    sa = sm.create_new_session()
    sa.session_id = "sess-a"
    sa.name = "会话A"
    sb = ChatSession(name="会话B")
    sb.session_id = "sess-b"
    sm.sessions.append(sb)
    engines: dict = {}

    def _factory(session):
        eng = _FakeEngine(session.session_id)
        engines[session.session_id] = eng
        return eng

    backend._session_engine_factory = _factory
    svc = backend.bind_service()
    return backend, svc, sa, sb, engines


def test_activity_feed_covers_background_session(qapp):
    """后台会话（非 UI 绑定）的流事件也进全局活动流，按 session_id 归属。"""
    backend, svc, sa, sb, engines = _make_multi_backend()
    backend.bind_ui_session("sess-a", sa)
    runner_b = backend.bind_ui_session("sess-b", sb)
    backend.bind_ui_session("sess-a", sa)  # B 转后台
    activity_feed._recent.clear()

    assert backend.send_to_session("sess-b", "后台任务", session=sb)
    engine_b = runner_b.engine
    engine_b.emit("tool_call_started", "call-1", "grep", {"query": "x"}, {})
    engine_b.emit("tool_result_received", "call-1", "grep", {"query": "x"}, {})
    engine_b.emit("stream_finished", "done")

    kinds = [(r["session_id"], r["event_type"]) for r in activity_feed.snapshot(20)]
    assert ("sess-b", "started") in kinds
    assert ("sess-b", "tool_started") in kinds
    assert ("sess-b", "tool_finished") in kinds
    assert ("sess-b", "finished") in kinds


def test_activity_feed_survives_session_switch(qapp):
    """切走再切回正在运行的会话，事件流不断供（不再依赖 _activity_session 单槽）。"""
    backend, svc, sa, sb, engines = _make_multi_backend()
    runner_a = backend.bind_ui_session("sess-a", sa)
    assert backend.send_message_to_engine("hi") is True
    activity_feed._recent.clear()

    backend.set_current_session(sb)
    backend.set_current_session(sa)
    activity_feed._recent.clear()

    runner_a.engine.emit("tool_call_started", "call-9", "bash", {"command": "ls"}, {})
    runner_a.engine.emit("stream_finished", "done")

    kinds = [(r["session_id"], r["event_type"]) for r in activity_feed.snapshot(20)]
    assert ("sess-a", "tool_started") in kinds
    assert ("sess-a", "finished") in kinds
