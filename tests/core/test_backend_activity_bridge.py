# -*- coding: utf-8 -*-
"""ChatBackend → ConversationService 事件桥。

真实引擎回调（set_callback 注册的那条链）必须把会话运行态同步进统一服务：
活动表（running / waiting_answer / error）+ 该会话的订阅者事件流。
"""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from app.core.conversation import events as ev
from app.core.conversation.activity import ActivityState
from app.core.conversation.backend import ChatBackend
from app.core.conversation.chat_session import SessionManager
from app.core.conversation.service import ConversationService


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
