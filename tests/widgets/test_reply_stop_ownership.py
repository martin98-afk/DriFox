"""停止收尾与会话消息按回复归属。"""

import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

from PyQt5.QtWidgets import QWidget

from plugins.session_backend.core.conversation.chat_session import ChatSession
from plugins.session_backend.core.conversation.execution import SessionExecution
from plugins.qt_frontend.main_widget import OpenAIChatToolWindow


def _make_widget_with_session(messages):
    widget = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    QWidget.__init__(widget)
    widget.session_manager = MagicMock()
    widget.session_manager.get_current_session.return_value = ChatSession(messages=messages)
    widget.history_manager = MagicMock()
    widget._truncation_sentinel = None
    return widget


def test_stop_metadata_stays_in_current_turn():
    widget = _make_widget_with_session([])
    widget._stop_elapsed = 2.0
    widget._round_model_snapshot = lambda: ("model", "current-config")
    widget._current_assistant_card = SimpleNamespace(_turn_id="new")
    session = widget.session_manager.get_current_session()
    old = {"role": "assistant", "content": "old"}
    session.messages = [{"role": "user", "_turn_id": "old"}, old]
    widget._persist_stop_elapsed()
    assert old == {"role": "assistant", "content": "old"}

    first = {"role": "assistant", "tool_calls": [{}]}
    last = {"role": "assistant", "content": "partial"}
    session.messages.extend(
        [
            {"role": "user", "_turn_id": "new"},
            first,
            {"role": "tool"},
            {"role": "user", "_hook_event": "PostToolUse"},
            last,
        ]
    )
    widget._persist_stop_elapsed()
    assert "elapsed" not in old and "config_id" not in old
    assert first["elapsed"] == last["elapsed"] == 2.0
    assert first["config_id"] == last["config_id"] == "current-config"


def test_reply_target_respects_interjections_hidden_events_and_ephemeral_boundaries():
    latest = OpenAIChatToolWindow._latest_reply_message
    old = {"role": "assistant", "content": "first"}
    second = {"role": "assistant", "content": "second"}
    messages = [{"role": "user", "_turn_id": "old"}, old]
    assert latest(messages, SimpleNamespace(_turn_id="next")) is None
    assert latest(messages, SimpleNamespace(_turn_id="next", _ephemeral_message_start=2)) is None
    assert latest([*messages, second], SimpleNamespace(_turn_id="next", _ephemeral_message_start=2)) is second
    interjection = [*messages, {"role": "user", "content": "插话"}, second]
    assert latest(interjection, SimpleNamespace()) is second
    hidden = {"role": "user", "_hook_injected": True, "_turn_id": "event"}
    assert latest([*messages, hidden, second], SimpleNamespace(_turn_id="event")) is second
    assert latest([*messages, hidden, second], SimpleNamespace(_turn_id="next")) is None


def test_two_stops_claim_their_own_worker_and_ignore_late_snapshot(qtbot, local_session_client, monkeypatch):
    widget = _make_widget_with_session([{"role": "user", "content": "second"}])
    widget._finalized_reply = None
    widget._is_destroyed = widget._session_switched = widget._pending_send_after_truncation = False
    widget._persist_stop_elapsed = widget._update_node_preview = MagicMock()
    widget._save_current_session_to_history = MagicMock()
    executor = SessionExecution(None, None, None, None)
    widget.backend, backend = local_session_client
    # 中断快照写回执行端持有的会话，窗口持有独立镜像。
    view = widget.session_manager.get_current_session()
    source = ChatSession(messages=[dict(m) for m in view.messages])
    source.session_id = view.session_id
    backend._session_manager = SimpleNamespace(get_all_sessions=lambda: [source])
    monkeypatch.setattr(backend, "_chat_engine", SimpleNamespace(is_streaming=False, conversation_executor=executor))
    delivered = []
    widget._interrupt_complete.connect(lambda msgs, token: delivered.append(token))
    widget._interrupt_complete.connect(widget._on_finalize_complete)
    release = threading.Event()
    workers = [MagicMock(), MagicMock()]
    tokens = [object(), object()]

    def old_snapshot():
        release.wait(5)
        return [{"role": "assistant", "content": "old"}]

    workers[0].get_interrupted_messages.side_effect = old_snapshot
    workers[1].get_interrupted_messages.return_value = [
        {"role": "user", "content": "second"},
        {"role": "assistant", "content": "new partial"},
    ]

    try:
        for worker, token in zip(workers, tokens):
            widget._reply_token = token
            worker.isRunning.return_value = False
            worker._executor_cleaned = False
            executor._finalize_worker = worker
            widget._launch_background_finalize()
            widget._launch_background_finalize()
            executor._on_worker_finished(worker)
        qtbot.waitUntil(lambda: bool(delivered), timeout=5000)
        workers[0].cleanup.assert_not_called()
        assert delivered == [tokens[1]]
    finally:
        release.set()
        qtbot.waitUntil(lambda: len(delivered) == 2, timeout=5000)
    assert delivered == [tokens[1], tokens[0]]
    assert widget.session_manager.get_current_session().messages[-1]["content"] == "new partial"
    assert source.messages == view.messages
    assert source.messages is not view.messages
    widget._save_current_session_to_history.assert_called_once()
    for worker in workers:
        worker.cleanup.assert_called_once()
        worker.get_interrupted_messages.assert_called_once()
