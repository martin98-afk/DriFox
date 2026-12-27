# -*- coding: utf-8 -*-
"""插话入队必须带当前会话归属（共享 hook 队列防跨会话消费）。

回归场景：backend._hook_message_queue 是 backend 级共享队列，所有在跑会话的
worker 都轮询它。插话不带 _delivery_session_id 时，会被别的会话 worker 取走
注入到错误会话（插话插到非当前会话 / 多个会话收到同一条消息）。
"""
from __future__ import annotations

import queue
from types import SimpleNamespace

import pytest

from plugins.conversation_engine.core.conversation.backend import ChatBackend
from plugins.conversation_engine.core.conversation.service import ConversationService


@pytest.fixture(autouse=True)
def _fresh_service():
    ConversationService.reset_instance()
    yield
    ConversationService.reset_instance()


def test_interject_entry_tags_current_session_delivery_id(qapp):
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    w = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    w._window_id = "win-interject"
    backend = ChatBackend(window_id="win-interject")
    backend._hook_message_queue = queue.Queue()
    session = SimpleNamespace(session_id="sess-a", messages=[], metadata={})
    session.add_user_message = lambda **kw: session.messages.append({"role": "user", **kw})
    w.backend = backend
    w.session_manager = SimpleNamespace(get_current_session=lambda: session)
    w._get_session_model_config = lambda sid: {}
    w._commit_message_change = lambda: None

    w._interject_entry({"text": "插话内容"}, show_user_card=False)

    msg = backend._hook_message_queue.get_nowait()
    assert msg["_interject"] is True
    assert msg["_delivery_session_id"] == "sess-a"
    assert session.messages and session.messages[0]["role"] == "user"
