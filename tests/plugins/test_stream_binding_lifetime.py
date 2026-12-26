"""真实 Qt 信号、轨迹采集器和能力池的联动。"""

from types import SimpleNamespace

import pytest
from PyQt5.QtCore import QObject, pyqtSignal

from app.plugins.capabilities.pool import CapabilityDenied
from app.plugins.capabilities.providers.ui_core import _stream_errors, _stream_subscribe
from app.plugins.capabilities.registry import CapabilityRegistry


class _Backend(QObject):
    stream_started = pyqtSignal()
    stream_finished = pyqtSignal(str)
    conversation_error = pyqtSignal(dict)

    def get_current_session(self):
        return None


def _pool(registry, backend):
    return registry.build_pool(
        plugin="agent_trace", host=SimpleNamespace(backend=backend), surface="ui", declared={"stream.subscribe"}
    )


def test_close_only_disconnects_one_group_and_cannot_reopen_after_disposal(qapp):
    reg, backend = CapabilityRegistry(), _Backend()
    reg.register("stream.subscribe", _stream_subscribe)
    subscribe = _pool(reg, backend)["stream.subscribe"]
    events = []
    first = subscribe("stream_finished", events.append)
    other = subscribe("stream_finished", events.append)
    assert first == other == ["stream_finished"]
    first.close()
    first.close()
    backend.stream_finished.emit("once")
    assert events == ["once"]
    reg.release_plugin("agent_trace")
    other.close()
    assert backend.receivers(backend.stream_finished) == 0
    with pytest.raises(CapabilityDenied):
        subscribe("stream_finished", events.append)


def test_partial_subscribe_failure_rolls_back_connected_slots(qapp):
    reg, backend = CapabilityRegistry(), _Backend()
    reg.register("stream.subscribe", _stream_subscribe)
    subscribe = _pool(reg, backend)["stream.subscribe"]
    with pytest.raises(TypeError):
        subscribe({"stream_started": lambda: None, "stream_finished": object()})
    assert not backend.receivers(backend.stream_started)
    reg.release_plugin("agent_trace")


def test_trace_follows_dependency_and_backend_without_duplicate_receivers(qapp, monkeypatch):
    from plugins.agent_trace.ui.trace_collector import TraceCollector

    reg = CapabilityRegistry()
    first, second = _Backend(), _Backend()
    active = SimpleNamespace(backend=first)
    collector = TraceCollector()
    calls = []
    monkeypatch.setattr(collector, "_on_stream_finished", calls.append)
    collector.attach(first, active, _pool(reg, first))
    assert not first.receivers(first.stream_finished)
    reg.register("stream.subscribe", _stream_subscribe)
    first.stream_finished.emit("first")
    assert calls == ["first"]
    reg.unregister("stream.subscribe")
    assert not first.receivers(first.stream_finished)
    reg.register("stream.subscribe", _stream_subscribe)
    for _ in range(20):
        reg.register("stream.subscribe", lambda host, ctx: _stream_subscribe(host, ctx))
        assert first.receivers(first.stream_finished) == 1
    collector.attach(None, active)
    assert not first.receivers(first.stream_finished)
    collector.attach(first, active, _pool(reg, first))
    assert first.receivers(first.stream_finished) == 1
    active.backend = second
    collector.attach(second, active, _pool(reg, second))
    first.stream_finished.emit("ignored")
    second.stream_finished.emit("second")
    assert calls == ["first", "second"]
    assert not first.receivers(first.stream_finished)
    monkeypatch.setattr(reg, "resolve_declared", lambda _: frozenset())
    reg.invalidate_declared("agent_trace")
    assert not second.receivers(second.stream_finished)
    collector.detach()
    reg.release_plugin("agent_trace")
    assert not reg._effects


@pytest.mark.parametrize("event", ["unregister", "replace", "revoke"])
def test_direct_subscriptions_end_with_their_own_binding(qapp, monkeypatch, event):
    reg, backend = CapabilityRegistry(), _Backend()
    reg.register("stream.subscribe", _stream_subscribe)
    bound = _pool(reg, backend)["stream.subscribe"]("stream_finished", lambda _: None)
    reg.register("session.read", lambda _: "unrelated")
    assert backend.receivers(backend.stream_finished) == 1
    if event == "revoke":
        monkeypatch.setattr(reg, "resolve_declared", lambda _: set())
        reg.invalidate_declared("agent_trace")
    elif event == "unregister":
        reg.unregister("stream.subscribe")
    else:
        reg.register("stream.subscribe", lambda *_: None)
    assert backend.receivers(backend.stream_finished) == 0
    assert bound._dispose is None
    bound.close()
    assert not reg._effects
    reg.clear()


def test_error_subscription_boolean_api_and_saved_subscriber_follow_authority(qapp, monkeypatch):
    reg, backend = CapabilityRegistry(), _Backend()
    reg.register("stream.errors", _stream_errors)
    pool = reg.build_pool(
        plugin="probe", host=SimpleNamespace(backend=backend), surface="ui", declared={"stream.errors"}
    )
    subscribe = pool["stream.errors"]
    events = []
    assert subscribe(events.append) is True
    backend.conversation_error.emit({"message": "first"})
    monkeypatch.setattr(reg, "resolve_declared", lambda _: set())
    reg.invalidate_declared("probe")
    assert not backend.receivers(backend.conversation_error)
    backend.conversation_error.emit({"message": "late"})
    assert events == [{"message": "first"}]
    with pytest.raises(CapabilityDenied):
        subscribe(events.append)
    reg.clear()
