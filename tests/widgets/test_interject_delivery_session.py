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

from plugins.session_backend.core.conversation.service import ConversationService


@pytest.fixture(autouse=True)
def _fresh_service():
    ConversationService.reset_instance()
    yield
    ConversationService.reset_instance()


def test_interject_entry_tags_current_session_delivery_id(local_session_client):
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    w = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    w._window_id = "win-interject"
    client, backend = local_session_client
    backend._hook_message_queue = queue.Queue()
    from plugins.session_backend.core.conversation.chat_session import ChatSession

    session = ChatSession()
    session.session_id = "sess-a"
    backend._session_manager = SimpleNamespace(get_all_sessions=lambda: [session])
    w.backend = client
    w.session_manager = SimpleNamespace(get_current_session=lambda: session)
    w._get_session_model_config = lambda sid: {}
    w._commit_message_change = lambda: None

    from plugins.session_backend.core.conversation.interjection import InterjectionGate

    gate = InterjectionGate("active")
    backend._service_instance = lambda: SimpleNamespace(snapshot=lambda sid: {"running": True, "request_id": "active"})
    backend.session_runner = lambda sid: SimpleNamespace(interjections=gate)
    assert w._interject_entry({"text": "插话内容"}, show_user_card=False)

    msg = backend._hook_message_queue.queue[0]
    assert msg["_interject"] is True
    assert msg["_delivery_request_id"] == "active"
    assert msg["_delivery_session_id"] == "sess-a"
    assert session.messages and session.messages[0]["role"] == "user"

    assert session.get_context_messages() == []
    assert client.withdraw_interject("插话内容", turn_id=msg["_turn_id"], session_id="sess-a")
    assert not session.messages and backend._hook_message_queue.empty()
    assert not client.withdraw_interject("插话内容", turn_id=msg["_turn_id"], session_id="sess-a")
    assert not w._interject_entry({"text": "迟到", "expected_request_id": "old"})
    assert w._interject_entry({"text": "正好收尾"})
    # 模拟最后一次 pending() 与 close() 之间到达的插话，不能被下一次请求误读。
    gate.close()
    gate.close()
    recovered = client.take_recovered_interjects("sess-a")
    assert [m["_interject_text"] for m in recovered] == ["正好收尾"]
    assert client.take_recovered_interjects("sess-a") == []
    assert not w._interject_entry({"text": "已结束"})
    assert not session.messages and backend._hook_message_queue.empty()


def test_interjection_state_has_no_fast_flash(qtbot):
    from plugins.qt_frontend.widgets.message_card import MessageCard

    card = MessageCard("user")
    qtbot.addWidget(card)
    card._interject_pending = True
    card.show_interjection_state()
    assert not getattr(card, "_interjection_label", None)
    qtbot.waitUntil(lambda: getattr(card, "_interjection_label", None) is not None, timeout=1600)
    label = card._interjection_label
    assert "等待" in label.text()
    card._interject_pending = False
    card.show_interjection_state()
    assert label.text() == "已接收"


@pytest.mark.parametrize("original", ["original", ""])
def test_delayed_send_binds_the_run_at_click(monkeypatch, original):
    from plugins.qt_frontend import main_widget as mw

    window = mw.OpenAIChatToolWindow.__new__(mw.OpenAIChatToolWindow)
    callbacks, submitted = [], []
    state = {"running": True, "request_id": original}
    window._deferred_send_pending = 0
    session = SimpleNamespace(session_id="same", metadata={})
    window.session_manager = SimpleNamespace(get_current_session=lambda: session)
    window.backend = SimpleNamespace(
        session_snapshot=lambda sid: state, queue_hook=lambda msg: submitted.append(msg) or False,
    )
    window._is_destroyed = False
    window._get_session_model_config = lambda sid: {}
    window._worker_actually_busy = lambda: True
    monkeypatch.setattr(mw.QTimer, "singleShot", lambda delay, callback: callbacks.append(callback))
    monkeypatch.setattr(mw.InfoBar, "warning", lambda **kwargs: None)
    window._schedule_busy_send("修改", [], "interject", False)
    state["request_id"] = "replacement"
    callbacks.pop()()
    assert [m["_delivery_request_id"] for m in submitted] == ([original] if original else [])


@pytest.mark.parametrize("claimed", [False, True])
def test_pending_card_undo_races_worker_without_stopping_or_truncating(qtbot, claimed):
    from PyQt5.QtWidgets import QPlainTextEdit
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    w = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    w._current_session_id = "same"
    w._is_streaming = True
    w.input_area = QPlainTextEdit("已有草稿")
    qtbot.addWidget(w.input_area)
    w._attachments = ["existing.png"]
    w._sync_input_draft_attachments = w._rebuild_attachment_chips = lambda: None
    attempts, removed = [], []
    w.backend = SimpleNamespace(withdraw_interject=lambda text, **kw: attempts.append((text, kw)) or not claimed)
    w._remove_interject_ghost_card = lambda text, turn_id: removed.append(turn_id)
    draft = dict(_delivery_session_id="same", _delivery_request_id="run", _turn_id="turn",
                 _interject_text="展开的文件内容", _raw_input_text="原文", _input_attachments=["note.txt"])
    card = SimpleNamespace(role="user", _interject_pending=True, _interjection_draft=draft)
    w._undo_from_message(card)
    assert w._is_streaming
    assert attempts == [("展开的文件内容", dict(turn_id="turn", session_id="same", request_id="run"))]
    assert removed == ([] if claimed else ["turn"])
    assert w.input_area.toPlainText() == ("已有草稿" if claimed else "已有草稿\n原文")
    assert w._attachments == (["existing.png"] if claimed else ["existing.png", "note.txt"])
