"""Local sidebar projections must never repeat a synchronous remote read or subscription."""

from types import SimpleNamespace
from unittest.mock import Mock

from plugins.session_service import connection as sessions
from plugins.session_storage.connection import _HistoryView


def test_history_navigation_revision_uses_member_not_group_and_no_rpc():
    history = _HistoryView.__new__(_HistoryView)
    history._rows = [
        dict(session_id="a", title="A", project="X", message_count=12, last_time="1"),
        dict(
            team_merged=True,
            session_id="b",
            title="team",
            message_count=999,
            members=[
                dict(session_id="b", title="B", project="Y", message_count=2, last_time="2"),
            ],
        ),
    ]
    assert history.navigation_revision("a") == ("1", 12, "A", "X")
    assert history.navigation_revision("b") == ("2", 2, "B", "Y")
    assert history.navigation_revision("missing") is None


def test_history_hover_uses_only_sidebar_member_fields(monkeypatch):
    from plugins.session_storage import connection as storage

    monkeypatch.setattr(storage, "_request", Mock(side_effect=AssertionError("hover must never issue an RPC")))
    history = _HistoryView.__new__(_HistoryView)
    history._rows = [dict(team_merged=True, session_id="a", title="团队", members=[
        dict(session_id="a", title="成员", project="P", preview="摘要", last_user_ts="1", last_time="2",
             worktree_path="/repo", messages=[{"role": "user", "content": "sensitive long body"}]),
    ])]
    result = history.frontend_session_hover("a")
    assert result == {"session_id": "a", "title": "成员", "project": "P", "worktree_path": "/repo",
                      "preview": "摘要", "last_user_ts": "1", "last_time": "2"}
    result["preview"] = "修改不回写"
    assert history.frontend_session_hover("a")["preview"] == "摘要"
    assert history.frontend_session_hover("missing") == {}
    storage._request.assert_not_called()


def test_existing_activity_watch_fans_out_without_rpc_and_survives_detach(monkeypatch):
    views = sessions.SessionViews()
    watch_close = Mock()
    views.activity_watch = watch_close
    views.clients["window"] = {}
    monkeypatch.setattr(sessions, "_client", views)
    monkeypatch.setattr(sessions, "_listeners", {})
    remote = Mock(side_effect=AssertionError("an existing watch must be reused"))
    monkeypatch.setattr(sessions, "_activity", remote)
    seen = []

    def first(sid, row):
        seen.append(("first", sid, row.state if row else None))
        sessions.activity("remove_activity_listener")(second)

    def second(sid, row):
        seen.append(("second", sid, None))

    sessions.activity("add_activity_listener")(first)
    sessions.activity("add_activity_listener")(second)
    sessions.activity("add_activity_listener")(first)
    views._activity_changed("a", dict(session_id="a", state="running"))
    assert seen == [("first", "a", "running")]
    assert views.active["a"].state == "running"
    views.clients.clear()
    views._unwatch()
    watch_close.assert_not_called()
    views._activity_changed("a", None)
    assert seen[-1] == ("first", "a", None)
    sessions.activity("remove_activity_listener")(first)
    watch_close.assert_called_once_with()
    assert views.activity_watch is None and not sessions._listeners
    remote.assert_not_called()


def test_early_activity_listener_keeps_legacy_remote_lifetime(monkeypatch):
    close = Mock()
    remote = Mock(return_value=Mock(return_value=close))
    monkeypatch.setattr(sessions, "_activity", remote)
    monkeypatch.setattr(sessions, "_client", None)
    monkeypatch.setattr(sessions, "_listeners", {})
    callback = Mock()
    sessions.activity("add_activity_listener")(callback)
    sessions.activity("add_activity_listener")(callback)
    remote.assert_called_once_with("add_activity_listener")
    sessions.activity("remove_activity_listener")(callback)
    close.assert_called_once_with()


def test_old_same_session_callback_cannot_jump_or_bind():
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
    from plugins.qt_frontend.widgets.conversation.session_support import _HistoryLoadRequest

    seen = []
    old = _HistoryLoadRequest("A", lambda prepared, req: seen.append(req.message_id), "M1")
    intermediate = _HistoryLoadRequest("B", lambda prepared, req: seen.append(req.message_id), "B")
    current = _HistoryLoadRequest("A", lambda prepared, req: seen.append(req.message_id), "M2")
    window = SimpleNamespace(_is_destroyed=False, _pending_history_load=intermediate, _loading_session_id="B")
    window._pending_history_load = current
    prepared = ({}, SimpleNamespace(session_id="A"), object())
    OpenAIChatToolWindow._on_history_load_ready(window, old, prepared)
    assert window._pending_history_load is current and not seen
    OpenAIChatToolWindow._on_history_load_ready(window, current, prepared)
    OpenAIChatToolWindow._on_history_load_ready(window, old, prepared)
    assert seen == ["M2"] and window._pending_history_load is None


def test_removed_and_recreated_activity_subscription_does_not_receive_old_event(monkeypatch):
    views = sessions.SessionViews()
    views.activity_watch = Mock()
    views.clients["window"] = {}
    monkeypatch.setattr(sessions, "_client", views)
    monkeypatch.setattr(sessions, "_listeners", {})
    seen = []

    def first(sid, row):
        if not seen:
            sessions.activity("remove_activity_listener")(second)
            sessions.activity("add_activity_listener")(second)
        seen.append("first")

    def second(sid, row):
        seen.append("second")

    sessions.activity("add_activity_listener")(first)
    sessions.activity("add_activity_listener")(second)
    views._activity_changed("a", None)
    assert seen == ["first"]
    views._activity_changed("a", None)
    assert seen == ["first", "first", "second"]


def test_history_flush_async_submits_original_operation_without_wait(monkeypatch):
    from concurrent.futures import Future

    from plugins.session_storage import connection as storage

    calls = []
    monkeypatch.setattr(storage, "submit", lambda operation, done, *args: calls.append((operation, done, args)))
    history = storage._HistoryView.__new__(storage._HistoryView)
    assert history.flush_async() is None
    operation, callback, args = calls.pop()
    assert operation is storage.gateway and args == ("history", "flush_async", (), {})
    reply = Future()
    reply.set_result(None)
    callback(reply)
