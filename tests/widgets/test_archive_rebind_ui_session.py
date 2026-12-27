# -*- coding: utf-8 -*-
"""归档/删除当前会话后新建会话：backend UI 绑定必须跟到新会话（防发送串台）。

回归场景：归档当前会话后 init_new_session_after_archive 只换了 session_manager
与 _current_session_id，没调 backend.bind_ui_session → _ui_session_id 停在旧会话，
新会话里发的消息经旧会话 runner/引擎派发，回答落到别的会话。
"""
from __future__ import annotations

import pytest

from plugins.conversation_engine.core.conversation.backend import ChatBackend
from plugins.conversation_engine.core.conversation.chat_session import SessionManager
from plugins.conversation_engine.core.conversation.service import ConversationService
from plugins.qt_frontend.widgets.ui_helpers import create_new_session_state, init_new_session_after_archive


class _FakeEngine:
    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.callbacks: dict = {}
        self.sent: list = []
        self.set_session_manager_calls: list = []
        self._streaming = False

    @property
    def is_streaming(self):
        return self._streaming

    def set_callback(self, name, cb):
        self.callbacks[name] = cb

    def clear_callbacks(self):
        self.callbacks.clear()

    def set_session_manager(self, manager):
        self.set_session_manager_calls.append(manager)

    def send_message(self, text, **kwargs):
        if self._streaming:
            return False
        self.sent.append((text, dict(kwargs)))
        self._streaming = True
        cb = self.callbacks.get("stream_started")
        if cb is not None:
            cb()
        return True

    def stop(self, timeout_ms=None):
        self._streaming = False
        return []

    def cleanup(self):
        self._streaming = False


class _TitleStub:
    def __init__(self):
        self.text = ""

    def setText(self, text):
        self.text = text


class _WidgetStub:
    def __init__(self):
        self.session_manager = None
        self._current_session_id = None
        self.title_edit = _TitleStub()


@pytest.fixture(autouse=True)
def _fresh_service():
    ConversationService.reset_instance()
    yield
    ConversationService.reset_instance()


def _make_backend():
    backend = ChatBackend(window_id="win-archive")
    sm = SessionManager()
    backend._session_manager = sm
    sa = sm.create_new_session()
    sa.session_id = "sess-a"
    sa.name = "会话A"
    engines: dict[str, _FakeEngine] = {}

    def _factory(session):
        eng = _FakeEngine(session.session_id)
        engines[session.session_id] = eng
        return eng

    backend._session_engine_factory = _factory
    svc = backend.bind_service()
    return backend, svc, sm, sa, engines


def test_init_new_session_after_archive_rebinds_ui_session(qapp):
    backend, svc, sm, sa, engines = _make_backend()
    runner_a = backend.bind_ui_session("sess-a", sa)
    widget = _WidgetStub()
    widget.session_manager = sm
    widget._current_session_id = "sess-a"

    new_state = create_new_session_state(sm, runner_a.engine)
    init_new_session_after_archive(widget, new_state, backend, lambda: None, lambda: None)

    new_id = new_state["new_session_id"]
    assert widget._current_session_id == new_id
    assert backend._ui_session_id == new_id
    assert backend._chat_engine is engines[new_id]

    sent = backend.send_message_to_engine("hi")

    assert sent is True
    assert [t for t, _ in engines[new_id].sent] == ["hi"]
    assert runner_a.engine.sent == []


def test_create_new_session_state_does_not_rebind_old_engine_session_manager(qapp):
    old_engine = _FakeEngine("sess-old")
    sm = SessionManager()

    state = create_new_session_state(sm, old_engine)

    assert old_engine.set_session_manager_calls == []
    assert state["new_session_id"] == state["new_session"].session_id
