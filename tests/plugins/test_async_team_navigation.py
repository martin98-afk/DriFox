"""Transport and identity boundaries for UI team operations."""

from concurrent.futures import Future
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.session_backend.services import team_navigation
from plugins.session_service import connection


@pytest.mark.parametrize("name,payload", [
    ("start_team_navigation", ("source", "template", ["leader"], {})),
    ("leave_team_navigation", ("source", {"run_id": "run"})),
])
def test_team_navigation_transport_waits_asynchronously(monkeypatch, name, payload):
    views = connection.SessionViews()
    remote = Mock(side_effect=AssertionError("team mutation cannot wait on Qt"))
    views.clients["t"] = {"exchange": remote}
    views.views["t"] = {}
    views.versions["t"] = 1
    done, send = Mock(), Mock()
    monkeypatch.setattr(connection, "submit", send)
    monkeypatch.setattr(views, "_accept", Mock(return_value={"ok": True}))
    views.command("t", name, done, *payload)
    operation, complete = send.call_args.args
    assert operation is remote and send.call_args.kwargs["name"] == name
    done.assert_not_called()
    receipt = Future()
    receipt.set_result((None, None, None))
    complete(receipt)
    done.assert_called_once_with({"ok": True}, None)
    remote.assert_not_called()


@pytest.mark.parametrize("operation,args", [
    (team_navigation.start, ("template", ["leader"], {})),
    (team_navigation.leave, ({"run_id": "run"},)),
])
def test_stale_team_mutation_does_not_touch_worker_state(operation, args):
    backend = SimpleNamespace(get_current_session=lambda: SimpleNamespace(session_id="changed"),
                              _ui_session_id="changed", owns_session=Mock(), _is_session_pinned=Mock())
    with pytest.raises(ValueError, match="对话已切换"):
        operation(backend, "old", *args)
    backend.owns_session.assert_not_called()
    backend._is_session_pinned.assert_not_called()
