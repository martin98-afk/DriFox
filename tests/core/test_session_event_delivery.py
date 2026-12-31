"""会话事件投递、插件换代和回合资源释放。"""

import weakref
from dataclasses import replace
from types import SimpleNamespace

import pytest

from drifox_zero import turns
from plugins.session_backend.core.conversation.service import ConversationService
from plugins.session_events import dependencies, events as ev, session_events
from plugins.tool_backend.toolkit.registry import ToolRegistry


@pytest.fixture
def listeners(monkeypatch):
    registry = ToolRegistry()
    grants = {"session.read"}
    monkeypatch.setattr(dependencies, "tools_registry", lambda: registry)
    monkeypatch.setattr(
        dependencies, "extensions_capabilities", SimpleNamespace(session_listener_grants=lambda _: grants)
    )
    return registry, grants


def test_listener_index_follows_reload_and_revocation(listeners, monkeypatch):
    registry, grants = listeners

    def first(event, ctx):
        return {}

    def second(event, ctx):
        return {}

    for name in ("a", "b"):
        registry.register(name, {}, source="plugin:one", danger="safe", metadata={"session_event": first})
    registry.register("other", {}, source="plugin:two", danger="safe", metadata={"session_event": second})

    def callbacks():
        return [(name, callback) for name, callback, _ in session_events.listeners()]

    assert callbacks() == [("one", first), ("two", second)]
    monkeypatch.setattr(registry, "list", lambda: pytest.fail("每次投递都枚举了无关工具"))
    old = turns.Version()
    previous = registry.snapshot()
    new = replace(previous["a"], metadata={"session_event": second})
    registry.replace_plugin_tools("one", previous, {"a": new}, None)
    assert callbacks() == [("two", second), ("one", second)]
    assert old.run(callbacks) == [("one", first), ("two", second)]
    grants.clear()
    assert not callbacks() and not old.run(callbacks)
    grants.add("session.read")
    registry.unregister_by_source("plugin:one")
    assert old.run(callbacks) == callbacks() == [("two", second)]


@pytest.mark.parametrize("terminal", ["finish", "abort"])
def test_closed_turn_releases_plugin_state_without_losing_final_event(listeners, terminal):
    registry, _ = listeners
    calls = []

    class Payload:
        pass

    def callback(event, ctx):
        local = ctx["local"]
        if event == "start":
            local["payload"] = Payload()
        calls.append((event, ctx.get("sequence"), weakref.ref(local["payload"]), id(local["payload"])))

    registry.register("a", {}, source="plugin:one", danger="safe", metadata={"session_event": callback})
    turn = session_events.TurnEvents("s")
    turn.emit("usage")
    turn.emit(terminal)
    turn.emit("usage")
    assert [row[:2] for row in calls] == [("start", None), ("usage", 1), (terminal, None)]
    assert len({row[3] for row in calls}) == 1
    assert all(row[2]() is None for row in calls)


def test_tool_binding_only_inherits_local_state_while_turn_is_open(listeners):
    from plugins.tool_backend.execution.python_provider import bind_python
    from tests.core.test_tool_resources_plugin_dispatch import _new_resources

    registry, _ = listeners
    registry.register(
        "a",
        {},
        source="plugin:one",
        danger="safe",
        impl=lambda tool_ctx: tool_ctx.get("turn_local", {}).get("key", "closed"),
        metadata={"session_event": lambda event, ctx: ctx["local"].update(key="active"), "legacy_services": []},
    )
    turn = session_events.TurnEvents("s")
    args = (_new_resources(), registry.get("a"), {}, "s", {"_session_events": turn})
    in_flight = bind_python(*args)
    turn.emit("finish")
    assert in_flight().content == "active"
    assert bind_python(*args)().content == "closed"


@pytest.mark.parametrize(
    ("kind", "extra"),
    [
        (ev.ERROR, {"message": "取消排队"}),
        (ev.RUN_FINISHED, {"ok": True}),
        (ev.RUN_FINISHED, {"ok": False}),
        (ev.RUN_STOPPED, {}),
    ],
)
def test_dropped_queued_request_preserves_waiting_activity(kind, extra):
    service = ConversationService(dispatcher=lambda *_: None)
    seen = []
    service.add_activity_listener(lambda sid, row: seen.append(row))
    request = service.send("s", "start")
    try:
        service.publish("s", ev.QUESTION_REQUESTED, {"call_id": "asking"})
        before = service.snapshot("s")
        seen.clear()
        service.publish("s", kind, {"request_id": "queued", "dropped": True, **extra})
        after = service.snapshot("s")
        assert after["seq"] == before["seq"] + 1 and after["request_id"] == request
        assert after["pending"] == before["pending"]
        assert after["activity"] == before["activity"] and not seen
    finally:
        service.publish("s", ev.RUN_STOPPED, {"request_id": request})


@pytest.mark.parametrize("event", [ev.PERMISSION_DECIDED, ev.QUESTION_ANSWERED])
def test_stale_interaction_reply_never_changes_new_pending_or_notifies_subscribers(event):
    service = ConversationService()
    received = []
    service.subscribe("s", lambda sid, event: received.append(event))
    service.publish("s", ev.PERMISSION_REQUESTED, {"call_id": "current"})
    before = service.snapshot("s")
    stale = service.publish("s", event, {"call_id": "old" if event == ev.PERMISSION_DECIDED else "current"})
    assert stale["stale"] and len(received) == 1
    assert service.snapshot("s") == before


def test_abort_during_usage_never_delivers_usage_after_abort(listeners):
    registry, _ = listeners
    calls = []

    def cancel(event, ctx):
        if event == "usage":
            turn.emit("abort")

    def record(event, ctx):
        calls.append(event)

    for name, callback in (("cancel", cancel), ("record", record)):
        registry.register(name, {}, source=f"plugin:{name}", danger="safe", metadata={"session_event": callback})
    turn = session_events.TurnEvents("s")
    turn.emit("usage")
    assert calls == ["start", "abort"]


def test_reentrant_error_dismissal_preserves_order_and_callback_context():
    from plugins.session_events.activity import ActivityState, ActivityTable

    table = ActivityTable()
    seen = []
    first, second = turns.Version(), turns.Version()

    def dismiss(sid, row):
        table.remove_listener(dismiss)
        second.run(table.dismiss_error, sid)

    table.add_listener(dismiss)
    table.add_listener(lambda sid, row: seen.append((sid, row and row.state, turns.current())))
    first.run(table.apply_event, "s", ev.ERROR, {"message": "failed"})
    assert seen == [("s", ActivityState.ERROR, first), ("s", None, second)]
    assert not table
