"""由公开事件服务验证撤权、监听器轮换及切换时的旧终态。"""

from plugins.qt_frontend.dependencies import session_intents, view_events
from plugins.session_events import session_events


def test_idle_ticket_belongs_to_granted_listener_and_session(monkeypatch):
    calls = []

    def listener(event, context):
        calls.append(event)
        if event == "start":
            context["local"]["key"] = context["key"]
        return {"key": "one", "valid": True, "text": "fragment"}

    grants = {"session.read", "session.send"}
    installed = [listener]
    monkeypatch.setattr(session_events, "listeners", lambda: iter([("demo", installed[0], grants)]))
    ticket, = session_intents.pending("a")["tickets"]
    assert not any(callable(field) for field in ticket)
    assert session_intents.idle("b", [ticket], lambda: False) == {}
    assert session_intents.idle("a", [ticket], lambda: True) == {"retry": True}
    assert session_intents.idle("a", [ticket], lambda: False)["ticket"] == ticket
    assert not session_events.TurnEvents("a", ticket=ticket).rejected
    grants.remove("session.send")
    assert not session_intents.valid(ticket, "a")
    grants.add("session.send")
    installed[0] = lambda *_: {"valid": True}
    assert not session_intents.valid(ticket, "a")
    session_intents.reject(ticket, "a")
    assert "rejected" not in calls


def test_receipt_and_terminal_order():
    event = {"request_id": "old", "call_id": "reused", "seq": 4}
    assert not view_events.accepts_receipt(event, "reused", {"seq": 5})
    assert not view_events.terminal("run_finished", event, {"request_id": "new"}, lambda: False)
    assert not view_events.terminal("run_finished", event, {"running": False, "queued": 1}, lambda: False)
    assert not view_events.terminal("run_finished", event, {}, lambda: True)
    assert view_events.terminal("run_finished", event, {"running": False}, lambda: True) == {"finish": True}


def test_activity_close_distinguishes_unread_error_and_running(monkeypatch):
    from types import SimpleNamespace
    from plugins.session_service import connection

    events = []
    rows = {"e": SimpleNamespace(state="error"), "r": SimpleNamespace(state="running")}
    actions = {
        "activity": rows.get,
        "dismiss_error": lambda sid: events.append(("dismiss", sid)),
        "snapshot": lambda sid: {"running": True},
        "stop": lambda sid: events.append(("stop", sid)),
    }
    monkeypatch.setattr(connection, "activity", actions.__getitem__)

    def close(sid):
        return connection._close_activity(
            sid, lambda s: events.append(("discard", s)), lambda s: events.append(("visible", s))
        )

    assert close("x") == "absent" and not events
    assert close("e") == "dismissed" and events == [("discard", "e"), ("dismiss", "e")]
    assert close("r") == "closed" and events[-3:] == [("discard", "r"), ("visible", "r"), ("stop", "r")]
