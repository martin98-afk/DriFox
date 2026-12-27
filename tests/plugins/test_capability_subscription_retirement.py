"""撤权、提供者替换、重载后，旧调用和已排队通知都不能交给新实例。"""

from types import SimpleNamespace

import pytest
from PyQt5.QtCore import QObject, pyqtSignal

from plugins.foundation.infra.ui_event_bus import UIEventBus
from drifox_zero.capabilities.pool import CapabilityDenied
from plugins.qt_frontend.capabilities import conversation as engine_ui
from plugins.foundation.capabilities.ui_core import _ui_events
from plugins.qt_frontend.capabilities import ui_core
from plugins.foundation.utils import info_bar_guard
from drifox_zero.capabilities.registry import CapabilityRegistry


@pytest.fixture
def reg():
    registry = CapabilityRegistry()
    yield registry
    registry.clear()


def view(reg, name, cid, host=None):
    return reg.build_pool(surface="ui", plugin=name, host=host, declared={cid})[cid]


def test_bus_same_callback_has_two_independent_owners(reg, monkeypatch):
    bus = UIEventBus()
    monkeypatch.setattr(UIEventBus, "_instance", bus)
    reg.register("ui.events", _ui_events)
    first, second = [view(reg, name, "ui.events")() for name in ("left", "right")]
    seen = []
    for api in (first, second):
        assert api["subscribe"]("topic", seen.append)
    monkeypatch.setattr(reg, "resolve_declared", lambda _: set())
    reg.invalidate_declared("left")
    second["publish"]("topic", n=1)
    assert seen == [{"n": 1}]
    for method, args in [("subscribe", ("topic", seen.append)), ("publish", ("topic",))]:
        with pytest.raises(CapabilityDenied):
            first[method](*args)
    reg.unregister("ui.events")
    assert not reg._effects and not bus._subs


def test_activity_listener_disposes_queued_notifications_and_detaches_once(reg, monkeypatch):
    from plugins.conversation_engine.core.conversation.service import ConversationService

    listeners, pending, received = [], [], []
    service = SimpleNamespace(add_activity_listener=listeners.append, remove_activity_listener=listeners.remove)
    monkeypatch.setattr(ConversationService, "get_instance", lambda: service)
    monkeypatch.setattr(info_bar_guard, "post_to_main", lambda fn: pending.append(fn) or True)
    cid = "conversation.activity"
    reg.register(cid, engine_ui._conversation_activity)
    subscribe = view(reg, "first", cid)["subscribe_states"]
    for i in range(10):
        close = subscribe(received.append)
        listeners[0]("a", None)
        if i == 9:
            reg.unregister(cid)
        close()
        close()
        assert not reg._effects and not listeners
    for deliver in pending:
        deliver()
    assert len(pending) == 10 and not received
    with pytest.raises(CapabilityDenied):
        subscribe(received.append)


def test_connect_reentering_unload_does_not_leak(reg, monkeypatch):
    bus = UIEventBus()
    monkeypatch.setattr(UIEventBus, "_instance", bus)
    reg.register("ui.events", _ui_events)
    subscribe = view(reg, "probe", "ui.events")()["subscribe"]
    original = bus.subscribe

    def stop_after_connect(*args, **kwargs):
        original(*args, **kwargs)
        reg.release_plugin("probe")

    monkeypatch.setattr(bus, "subscribe", stop_after_connect)
    with pytest.raises(CapabilityDenied):
        subscribe("topic", lambda _: None)
    assert not bus._subs and not reg._effects


def test_window_unload_disconnects_exact_connection(reg, qapp, monkeypatch):
    class Tabs(QObject):
        activeTabChanged = pyqtSignal(int)

    tabs = Tabs()
    monkeypatch.setattr(ui_core, "_resolve_tab_window", lambda: tabs)
    reg.register("window.events", ui_core._window_events)
    calls = []
    first, other = (view(reg, owner, "window.events") for owner in ("one", "two"))
    first(calls.append)
    other(calls.append)
    reg.release_plugin("one")
    tabs.activeTabChanged.emit(1)
    assert calls == [1]
    reg.unregister("window.events")
    assert not tabs.receivers(tabs.activeTabChanged) and not reg._effects
    with pytest.raises(CapabilityDenied):
        first(calls.append)


def test_question_subscription_follows_authority(reg, monkeypatch):
    listeners = set()
    win = SimpleNamespace(
        question_control_subscribe=lambda callback: listeners.add(callback) or True,
        question_control_unsubscribe=lambda callback: listeners.remove(callback) or True,
    )
    cid = "question.control"
    reg.register(cid, ui_core._question_control)
    api = view(reg, "questions", cid, win)
    seen = []
    assert api["subscribe"](seen.append)
    assert api["unsubscribe"](seen.append)
    assert not listeners and not reg._effects
    assert api["subscribe"](seen.append)
    notify = next(iter(listeners))
    notify(1)
    monkeypatch.setattr(reg, "resolve_declared", lambda _: set())
    reg.invalidate_declared("questions")
    notify(2)
    assert seen == [1] and not listeners
    with pytest.raises(CapabilityDenied):
        api["subscribe"](seen.append)
