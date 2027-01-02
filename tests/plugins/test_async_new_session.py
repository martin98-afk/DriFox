from concurrent.futures import Future
from unittest.mock import Mock

from plugins.session_service import connection


def test_create_session_waits_for_async_receipt_without_sync_transport(monkeypatch):
    views = connection.SessionViews()
    remote = Mock(side_effect=AssertionError("sync transport must not be called"))
    views.clients['t'] = {'exchange': remote}
    views.views['t'] = {}
    views.versions['t'] = 1
    done = Mock()
    session = object()
    monkeypatch.setattr(views, '_accept', Mock(return_value=session))
    submissions = []
    monkeypatch.setattr(connection, 'submit', lambda op, callback, **kw: submissions.append((op, callback, kw)))
    views.command('t', 'submit_create_session', done)
    op, complete, payload = submissions.pop()
    assert op is remote and payload['name'] == 'create_session' and payload['kind'] == 'command'
    done.assert_not_called()
    reply = Future()
    reply.set_result((None, None, None))
    complete(reply)
    done.assert_called_once_with(session, None)
    remote.assert_not_called()


def test_select_new_session_waits_for_async_receipt_without_sync_transport(monkeypatch):
    views = connection.SessionViews()
    remote = Mock(side_effect=AssertionError("sync select must not be called"))
    views.clients['t'] = {'exchange': remote}
    views.views['t'] = {}
    views.versions['t'] = 1
    done = Mock()
    submissions = []
    monkeypatch.setattr(connection, 'submit', lambda op, callback, **kw: submissions.append((op, callback, kw)))
    monkeypatch.setattr(views, '_accept', Mock(return_value=True))
    views.command('t', 'submit_select_session', done, 'new-id')
    op, complete, payload = submissions.pop()
    assert op is remote and payload['name'] == 'select' and payload['kind'] == 'command'
    assert payload['args'] == ['new-id']
    done.assert_not_called()
    reply = Future()
    reply.set_result((True, None, None))
    complete(reply)
    done.assert_called_once_with(True, None)
    remote.assert_not_called()


def test_shared_project_commit_requires_current_member_in_expected_run():
    from plugins.session_backend.services.clients import _commit_shared_project

    manager = Mock()
    manager.get_member_run_id.return_value = 'actual'
    assert _commit_shared_project(manager, 'member', 'stale', 'new-project') is False
    manager.set_project_for_run_id.assert_not_called()
    assert _commit_shared_project(manager, 'member', 'actual', 'new-project') is True
    manager.set_project_for_run_id.assert_called_once_with('new-project', 'actual')
