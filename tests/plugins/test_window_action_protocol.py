"""从 Qt 公开依赖验证窗口动作隔离与撤销。"""

from plugins.qt_frontend.dependencies import window_actions
from plugins.session_backend.core.conversation import action_queue


def test_scoped_delivery_and_cancellation(monkeypatch):
    queue = action_queue.WindowActionQueue()
    monkeypatch.setattr(action_queue, "_QUEUE", queue)
    seen = []
    close = window_actions.subscribe("w", seen.append, lambda *_: False, lambda *_: False, lambda _: False)
    try:
        queue.enqueue("foreign", "send", {})
        queue.enqueue("w", "handoff", {"expected_session_id": "a"})
        queue.enqueue("w", "send", {"expected_session_id": "b"})
        queue.enqueue("w", "send", {})
        assert seen == ["w"] * 3
        delivered = []
        assert window_actions.dispatch(
            "w", "a", {"send": delivered.append}, busy=lambda: True, running=lambda sid: sid == "a",
        ) == 1
        assert delivered == [{"expected_session_id": "b"}]
        window_actions.discard("w", "a", "b")
        assert window_actions.pending("w", "b")
        window_actions.discard("w", "b", "b")
        assert not window_actions.pending("w") and window_actions.pending("foreign")
    finally:
        close()
        close()
    queue.enqueue("w", "send", {})
    assert len(seen) == 3


def test_background_interrupt_requires_owner(monkeypatch):
    from plugins.session_service import window_actions as service

    stopped = []
    monkeypatch.setattr(service, "activity", {"snapshot": lambda sid: {"queued": 1}, "stop": stopped.append}.__getitem__)
    assert window_actions.interrupt("a", "a", lambda _: True)
    assert not window_actions.interrupt("b", "a", lambda _: False)
    assert not window_actions.interrupt("c", "a", lambda _: True)
    assert stopped == ["c"]


def test_detached_owner_overrides_cached_session(qapp):
    from types import SimpleNamespace

    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    backend = SimpleNamespace(owns_session=lambda _: False, session_by_id=lambda _: object())
    assert not OpenAIChatToolWindow._session_in_window(SimpleNamespace(backend=backend), "moved")


def test_bound_queue_never_restarts_as_new_turn():
    idle = dict(worker_busy=lambda: False, submitting=lambda: False, running=lambda: False)
    assert window_actions.busy_route("queue", None, "first", **idle) == "queue"
    assert window_actions.busy_route("interject", "TeamMail", "first", **idle) == "queue"
    assert window_actions.busy_route("queue", None, None, **idle) == "new"
