"""回归：空闲父会话收到子代理结果后应启动新轮，繁忙时只入 hook 队列。"""

from types import SimpleNamespace


def _make_target(monkeypatch, *, busy: bool, background: bool = False):
    from plugins.conversation_engine.capabilities import ui_core

    calls = {"deliver": [], "send": [], "send_to_session": []}

    class _Backend:
        chat_engine = SimpleNamespace(is_streaming=busy)

        def _internal_delivery_is_busy(self, session_id):
            return busy

        def deliver_internal_message(self, text, **kwargs):
            calls["deliver"].append((text, kwargs))
            return True

        def send_message_to_engine(self, text, **kwargs):
            calls["send"].append((text, kwargs))
            return True

        def get_current_session(self, session_id=""):
            return sessions.get(session_id or "parent")

        def send_to_session(self, session_id, text, **kwargs):
            calls["send_to_session"].append((session_id, text, kwargs))
            return "request-1"

    session = SimpleNamespace(session_id="parent")
    current = SimpleNamespace(session_id="current") if background else session
    sessions = {"parent": session, "current": current}
    backend = _Backend()
    target = SimpleNamespace(
        _window_id="w-parent",
        backend=backend,
        session_manager=SimpleNamespace(
            get_current_session=lambda: current,
            get_all_sessions=lambda: [current, session] if background else [session],
        ),
    )
    monkeypatch.setattr(ui_core, "_resolve_window_by_id", lambda wid: target if wid == "w-parent" else None)
    return target, calls


def test_idle_internal_delivery_starts_parent_turn_without_duplicate_message(monkeypatch):
    from plugins.conversation_engine.capabilities.ui_core import _session_control

    target, calls = _make_target(monkeypatch, busy=False)
    send = _session_control(target)["send"]

    assert (
        send(
            "子代理结果",
            expected_session_id="parent",
            event_id="task-1",
            hook_event="SubAgentFinished",
            mode="queue",
        )
        is True
    )

    assert len(calls["deliver"]) == 1
    assert len(calls["send_to_session"]) == 1
    assert calls["send"] == []
    session_id, text, kwargs = calls["send_to_session"][0]
    assert session_id == "parent"
    assert text == "子代理结果"
    assert kwargs == {
        "session": target.backend.get_current_session("parent"),
        "_hook_event": "SubAgentFinished",
        "_delivery_id": "task-1",
        "_hook_injected": True,
    }


def test_busy_internal_delivery_does_not_start_a_second_parent_turn(monkeypatch):
    from plugins.conversation_engine.capabilities.ui_core import _session_control

    target, calls = _make_target(monkeypatch, busy=True)
    send = _session_control(target)["send"]

    assert (
        send(
            "子代理结果",
            expected_session_id="parent",
            event_id="task-2",
            hook_event="SubAgentFinished",
            mode="queue",
        )
        is True
    )

    assert len(calls["deliver"]) == 1
    assert calls["send"] == []
    assert calls["send_to_session"] == []


def test_idle_background_parent_turn_does_not_rebind_current_session(monkeypatch):
    from plugins.conversation_engine.capabilities.ui_core import _session_control

    target, calls = _make_target(monkeypatch, busy=False, background=True)
    send = _session_control(target)["send"]

    assert (
        send(
            "后台子代理进展",
            expected_session_id="parent",
            event_id="task-bg",
            hook_event="SubAgentMessage",
            mode="queue",
        )
        is True
    )

    assert len(calls["send_to_session"]) == 1
    assert calls["send_to_session"][0][0] == "parent"
    assert calls["send_to_session"][0][2]["session"].session_id == "parent"
    assert calls["send"] == [], "后台会话不应通过重绑 UI session 再启动"
