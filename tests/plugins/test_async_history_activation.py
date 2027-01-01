"""Asynchronous history activation stays on the capability port and rejects stale selection."""

from types import SimpleNamespace
from unittest.mock import Mock

from plugins.session_backend.services.clients import Client
from plugins.session_service.connection import SessionViews


def test_activation_rejects_wrong_expected_session_before_mutation():
    backend = SimpleNamespace(
        history_manager=Mock(),
        get_current_session=lambda: SimpleNamespace(session_id="current"),
        _ui_session_id="current",
    )
    client = SimpleNamespace(backend=backend)
    receipt = Client.command(client, "activate_history", "other", expected_session_id="old", navigation="n")
    assert receipt["status"] == "stale"
    assert not backend.history_manager.mock_calls


def test_async_transport_uses_capability_submit_not_sync_request(monkeypatch):
    from plugins.session_service import connection
    from concurrent.futures import Future

    views = SessionViews()
    remote = Mock(side_effect=AssertionError("sync transport must not be called"))
    views.clients["t"] = {"exchange": remote, "async_history_activation": True}
    views.views["t"] = {}
    views.versions["t"] = 1
    done = Mock()
    accepted = {"status": "activated", "session_id": "after", "navigation": "n"}
    monkeypatch.setattr(views, "_accept", Mock(return_value=accepted))
    calls = []
    monkeypatch.setattr(connection, "submit", lambda op, callback, **kw: calls.append((op, callback, kw)))
    assert (
        views.command(
            "t",
            "submit_history_activation",
            done,
            "after",
            expected_session_id="before",
            navigation="n",
            ticket="ticket",
        )
        is None
    )
    op, cb, kw = calls.pop()
    assert op is remote and kw["name"] == "activate_history" and kw["kind"] == "command"
    assert kw["version"] == 1 and kw["args"] == ["after"]
    assert kw["kwargs"] == {"expected_session_id": "before", "navigation": "n", "ticket": "ticket", "generation": 1}
    done.assert_not_called()
    future = Future()
    future.set_result((accepted, None, None))
    cb(future)
    done.assert_called_once_with({**accepted, "view_revision": 1}, None)
    remote.assert_not_called()


def test_old_worker_never_submits_unknown_activation(monkeypatch):
    views = SessionViews()
    views.clients["t"] = {}
    callback = Mock()
    request = Mock()
    monkeypatch.setattr(views, "_request", request)
    views.command("t", "submit_history_activation", callback, "id")
    assert callback.call_args[0][0] is None
    assert isinstance(callback.call_args[0][1], RuntimeError)
    request.assert_not_called()


def test_pending_draft_owner_is_previous_session():
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    previous = SimpleNamespace(
        session_id="old", messages=[{"role": "user", "content": "old"}], metadata={}, originating_project="default"
    )
    window = SimpleNamespace(
        _history_activation_pending={"previous": previous},
        _current_session_id="old",
        _is_streaming=True,
        session_manager=SimpleNamespace(get_current_session=lambda: SimpleNamespace(session_id="new")),
    )
    assert OpenAIChatToolWindow._input_draft_key(window) == "old"


def test_backend_generation_rejects_replayed_selection_without_reading_history():
    backend = SimpleNamespace(
        history_manager=Mock(),
        get_current_session=Mock(return_value=SimpleNamespace(session_id="A")),
        _ui_session_id="A",
    )
    client = SimpleNamespace(backend=backend, history_activation_generation=7)
    result = Client.command(client, "activate_history", "B", expected_session_id="A", navigation="n", generation=7)
    assert result["status"] == "stale"
    backend.get_current_session.assert_not_called()
    assert not backend.history_manager.mock_calls


def test_projection_version_check_is_local_and_rejects_old_snapshot():
    views = SessionViews()
    views.clients["t"] = {"exchange": Mock(side_effect=AssertionError("unexpected RPC"))}
    views.current["t"] = "sid"
    views.versions["t"] = 7
    assert views.state("t", "navigation_projection_current", "sid", 7)
    assert not views.state("t", "navigation_projection_current", "sid", 6)
    assert not views.state("t", "navigation_projection_current", "other", 7)
