"""回归：空闲父会话收到子代理结果后应启动新轮，繁忙时只入 hook 队列。"""

from types import SimpleNamespace


def _make_target(monkeypatch, *, busy: bool):
    from app.plugins.capabilities.providers import ui_core

    calls = {"deliver": [], "send": []}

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

    session = SimpleNamespace(session_id="parent")
    backend = _Backend()
    target = SimpleNamespace(
        _window_id="w-parent",
        backend=backend,
        session_manager=SimpleNamespace(
            get_current_session=lambda: session,
            get_all_sessions=lambda: [session],
        ),
    )
    monkeypatch.setattr(ui_core, "_resolve_window_by_id", lambda wid: target if wid == "w-parent" else None)
    return target, calls


def test_idle_internal_delivery_starts_parent_turn_without_duplicate_message(monkeypatch):
    from app.plugins.capabilities.providers.ui_core import _session_control

    target, calls = _make_target(monkeypatch, busy=False)
    send = _session_control(target)["send"]

    assert send(
        "子代理结果",
        expected_session_id="parent",
        event_id="task-1",
        hook_event="SubAgentFinished",
        mode="queue",
    ) is True

    assert len(calls["deliver"]) == 1
    assert len(calls["send"]) == 1
    text, kwargs = calls["send"][0]
    assert text == "子代理结果"
    assert kwargs == {
        "_target_session_id": "parent",
        "_hook_event": "SubAgentFinished",
        "_delivery_id": "task-1",
        "_hook_injected": True,
    }


def test_busy_internal_delivery_does_not_start_a_second_parent_turn(monkeypatch):
    from app.plugins.capabilities.providers.ui_core import _session_control

    target, calls = _make_target(monkeypatch, busy=True)
    send = _session_control(target)["send"]

    assert send(
        "子代理结果",
        expected_session_id="parent",
        event_id="task-2",
        hook_event="SubAgentFinished",
        mode="queue",
    ) is True

    assert len(calls["deliver"]) == 1
    assert calls["send"] == []

