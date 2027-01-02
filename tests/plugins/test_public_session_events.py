"""通过公开能力池测试 Qt 投递、会话归属和展示隔离。"""

from threading import Thread
from types import SimpleNamespace

import pytest
from PyQt5.QtCore import QObject, pyqtSignal
from PyQt5.QtWidgets import QWidget

from drifox_zero.capabilities.registry import CapabilityRegistry
from plugins.qt_frontend.capabilities.conversation import _conversation_activity
from plugins.qt_frontend.capabilities.ui_core import _stream_errors, _stream_subscribe, _ui_session_preview
from plugins.session_events import activity_feed


class Client(QObject):
    session_event = pyqtSignal(str, str, dict)
    conversation_error = pyqtSignal(dict)
    stream_chunk = pyqtSignal(str)
    tool_result_received = pyqtSignal(str, str, dict, object)
    model_input_captured = pyqtSignal(str, str, object)
    reasoning_content = pyqtSignal(str)
    ui_session_event = pyqtSignal(str, object)

    def owns_session(self, sid):
        return sid in {"current", "background"}


@pytest.fixture
def desktop(qapp):
    reg = CapabilityRegistry()
    caps = {
        "stream.subscribe": _stream_subscribe,
        "stream.errors": _stream_errors,
        "conversation.activity": _conversation_activity,
        "ui.session_preview": _ui_session_preview,
    }
    for name, provider in caps.items():
        reg.register(name, provider, surface="ui")
    host = SimpleNamespace(backend=Client(), _window_id="w")
    try:
        yield host, reg.build_pool(plugin="probe", host=host, surface="ui", declared=set(caps))
    finally:
        reg.clear()


def test_order_ownership_and_public_fields(desktop):
    host, pool = desktop
    client = host.backend
    events = []
    bound = pool["stream.subscribe"](
        ["session_event", "stream_chunk", "tool_result_received", "model_input_captured",
         "reasoning_content", "ui_session_event", "conversation_error", "destroyed"],
        lambda *args: events.append(args),
    )
    assert bound == ["session_event", "stream_chunk", "tool_result_received"]
    emit = client.session_event.emit
    emit("background", "stream_started", {"messages": ["private"]})
    emit("other", "stream_started", {})
    emit("current", "stream_started", {"session_id": "other"})
    emit("current", "stream_finished", {"dropped": True})
    emit("current", "internal", {"response": "hidden"})
    client.stream_chunk.emit("a")
    client.tool_result_received.emit("t", "read", {"path": "hidden"}, {"body": "hidden"})
    emit("background", "stream_finished", {"response": "done", "context": ["hidden"]})
    assert events == [
        ("background", "stream_started", {}),
        ("a",),
        ("t", "read", {}, {}),
        ("background", "stream_finished", {"response": "done"}),
    ]
    host.backend = Client()
    client.stream_chunk.emit("stale")
    assert len(events) == 4


def test_error_scope_and_queued_close(desktop, qapp):
    host, pool = desktop
    events = []
    assert pool["stream.errors"](events.append) is True
    payload = dict(window_id="w", session_id="current", message="retry")
    emit = host.backend.conversation_error.emit
    emit(dict(payload, session_id="other"))
    emit(dict(payload, window_id="other"))
    emit(dict(payload, message={"messages": ["hidden"]}))
    emit(dict(payload, config={"key": "hidden"}))
    assert events == [payload]
    bound = pool["stream.subscribe"]("stream_chunk", events.append)
    thread = Thread(target=host.backend.stream_chunk.emit, args=("late",))
    thread.start()
    thread.join()
    bound.close()
    qapp.processEvents()
    assert events == [payload]


def test_activity_consumer_copy_and_tool_summary(desktop, monkeypatch):
    from collections import deque

    monkeypatch.setattr(activity_feed, "_recent", deque(maxlen=200))
    _, pool = desktop
    api = pool["conversation.activity"]
    api["subscribe"](lambda row: row.update(summary="changed", messages=["hidden"]))
    seen = []
    api["subscribe"](seen.append)
    summary = activity_feed.tool_summary("tool_started", "shell", ("t", "shell", {"command": "private"}))
    activity_feed.publish("w", SimpleNamespace(session_id="current", name="title"), "tool_started", summary)
    assert seen == api["snapshot"](1)
    assert seen[0]["summary"] == "正在运行命令" and "messages" not in seen[0]


def test_preview_is_display_only(desktop, qtbot, monkeypatch):
    _, pool = desktop
    owner = QWidget()
    qtbot.addWidget(owner)
    owner.show()
    card = pool["ui.session_preview"](owner)
    monkeypatch.setattr(card, "git_labels", lambda *args: ("", "", ""))
    row = dict(title="test", state="thinking", messages=["hidden"], desc={"context": "private"})
    try:
        card.show_for_row(owner, 0, 20, row)
        assert card._payload == {"title": "test", "state": "streaming"}
        assert row["state"] == "thinking"
    finally:
        card.hide_card()


def test_qt_short_slot_and_deleted_receiver(desktop):
    from PyQt5 import sip

    host, pool = desktop
    seen = []

    class Receiver(QObject):
        def changed(self):
            seen.append(True)

    receiver = Receiver()
    bound = pool["stream.subscribe"]("stream_chunk", receiver.changed)
    host.backend.stream_chunk.emit("one")
    sip.delete(receiver)
    host.backend.stream_chunk.emit("two")
    bound.close()
    assert seen == [True]
