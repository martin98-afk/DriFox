from types import SimpleNamespace
from unittest.mock import Mock

from plugins.session_backend.services.clients import Client
from plugins.session_service import connection


def test_stale_startup_workdir_does_not_touch_selected_session():
    backend = SimpleNamespace(current_project="current", _ui_session_id="new", tool_resources=Mock())
    result = Client.command(SimpleNamespace(backend=backend), "sync_startup_workdir", "current", "old", None)
    assert result is None
    assert not backend.tool_resources.mock_calls


def test_startup_workdir_dispatch_never_uses_sync_transport(monkeypatch):
    views = connection.SessionViews()
    remote = Mock(side_effect=AssertionError("startup workdir must not wait on Qt"))
    views.clients['t'] = {'exchange': remote}
    views.views['t'] = {}
    views.versions['t'] = 1
    send = Mock()
    monkeypatch.setattr(connection, 'submit', send)
    views.command('t', 'submit_startup_workdir', Mock(), 'project', 'sid', None)
    assert send.call_args.kwargs['name'] == 'sync_startup_workdir'
    assert send.call_args.kwargs['args'] == ['project', 'sid', None]
    remote.assert_not_called()


def test_subagent_cleanup_uses_async_storage_gateway(monkeypatch):
    from plugins.session_storage import connection as storage

    send = Mock()
    monkeypatch.setattr(storage, 'submit', send)
    sync_gateway = Mock(side_effect=AssertionError('log cleanup must not wait on Qt'))
    monkeypatch.setattr(storage, 'gateway', sync_gateway)
    storage.engine.schedule_subagent_cleanup_async(14)
    gateway, settled, group, name, args, kwargs = send.call_args.args
    assert gateway is sync_gateway and callable(settled)
    assert (group, name, args, kwargs) == ('store', 'schedule_subagent_cleanup', (14,), {})
    sync_gateway.assert_not_called()


def test_preparation_receipt_uses_async_transport(monkeypatch):
    from concurrent.futures import Future

    views = connection.SessionViews()
    remote = Mock(side_effect=AssertionError("startup preparation must not wait"))
    views.clients["t"] = {"exchange": remote}
    views.views["t"] = {}
    views.versions["t"] = 1
    done = Mock()
    send = Mock()
    monkeypatch.setattr(connection, "submit", send)
    monkeypatch.setattr(views, "_accept", Mock(return_value=None))
    views.command("t", "submit_startup_preparation", done, "prepare_engines")
    _, complete = send.call_args.args
    assert send.call_args.kwargs["name"] == "prepare_engines"
    done.assert_not_called()
    result = Future()
    result.set_result((None, None, None))
    complete(result)
    done.assert_called_once_with(None, None)
    remote.assert_not_called()
