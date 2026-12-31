# -*- coding: utf-8 -*-
"""插话必须带目标会话归属：同窗口并行会话共用一个 hook 队列时，
只有发起插话的会话 worker 能消费，其它会话 worker 不得抢先消费。"""
import queue
from types import SimpleNamespace as NS
from unittest.mock import Mock

from plugins.foundation.infra.dispatch import Worker

from plugins.model_backend.inference.model_exchange import ModelExchange
from plugins.session_backend.core.conversation.backend import _put_hook_message
from plugins.qt_frontend.main_widget import OpenAIChatToolWindow


def _make_widget(target_sid="session-A"):
    w = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    w._window_id = "win-test"
    w._is_destroyed = False
    w._current_session_id = target_sid
    session = NS(session_id=target_sid, metadata={}, add_user_message=Mock())
    w.session_manager = Mock()
    w.session_manager.get_current_session.return_value = session
    messages = queue.Queue()
    w.backend = NS(
        session_snapshot=lambda sid: {"running": True, "request_id": "run"},
        queue_hook=lambda message: _put_hook_message(messages, message),
    )
    w.messages = messages
    w._get_session_model_config = lambda sid: {}
    w._commit_message_change = lambda: None
    return w


def _make_worker(session_id, hook_queue):
    worker = ModelExchange.__new__(ModelExchange)
    Worker.__init__(worker)
    worker.tool_resources = NS(_backend=NS(_hook_message_queue=hook_queue))
    worker.session_id = session_id
    worker._delivery_request_id = "run"
    worker._live_messages = []
    worker._append_to_api_cache = Mock()
    worker._trigger_interject_user_hooks = lambda m: [m]
    worker._emit_with_callback = Mock()
    return worker


def test_interject_only_consumed_by_its_own_session_worker():
    widget = _make_widget("session-A")
    assert OpenAIChatToolWindow._interject_entry(
        widget, {"text": "只给 A 的插话"}, show_user_card=False,
    )
    q = widget.messages

    stale = _make_worker("session-A", q)
    stale._delivery_request_id = "ended"
    stale._inject_pending_hook_messages([], include_team_mail=False)
    assert not stale._live_messages and q.qsize() == 1
    other = _make_worker("session-B", q)
    other_session = []
    other._inject_pending_hook_messages(other_session, include_team_mail=False)
    assert other_session == []
    assert other._live_messages == []
    assert not q.empty(), "别的会话 worker 不得消费别人的插话，必须放回队列"
    assert all(
        call.args[0] != "queued_user_injected"
        for call in other._emit_with_callback.call_args_list
    )

    owner = _make_worker("session-A", q)
    owner_session = []
    owner._inject_pending_hook_messages(owner_session, include_team_mail=False)
    assert [(m["role"], m["content"]) for m in owner_session] == [
        ("user", "只给 A 的插话")
    ]
    assert owner_session == owner._live_messages, "插话必须同步进本会话 live messages"
