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


def test_startup_preparation_uses_async_transport(monkeypatch):
    views = connection.SessionViews()
    remote = Mock(side_effect=AssertionError("startup must not wait on Qt"))
    views.clients['t'] = {'exchange': remote}
    views.views['t'] = {}
    submissions = []
    monkeypatch.setattr(connection, 'submit', lambda op, callback, **kw: submissions.append((op, callback, kw)))
    for name in ('prepare_memory', 'warm_lsp', 'prepare_tools', 'prepare_engines', 'warm_git'):
        done = Mock()
        views.command('t', 'submit_startup_preparation', done, name)
        op, complete, payload = submissions.pop()
        assert op is remote and payload['name'] == name and payload['kind'] == 'command'
        done.assert_not_called()
        reply = Future()
        reply.set_result((None, None, None))
        complete(reply)
        done.assert_called_once_with(None, None)
    remote.assert_not_called()


def test_welcome_context_reads_only_window_workdir_projection():
    from types import SimpleNamespace

    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    class Backend:
        def __getattr__(self, attr):
            raise AssertionError(f"welcome context must not query backend.{attr}")

    view = SimpleNamespace(backend=Backend(), _current_project='current', _current_workdir={'other': '/old'},
                           _build_ui_services=dict, _build_ui_capabilities=dict)
    context = OpenAIChatToolWindow._build_ui_context
    assert context(view)['project_root'] == ''
    view._current_workdir['current'] = '/current'
    assert context(view)['project_root'] == '/current'
    view._is_temp_scope = True
    assert context(view)['project_root'] == ''
    view._projected_temp_workdir = '/temporary'
    assert context(view)['project_root'] == '/temporary'


def test_ordinary_select_commits_model_without_scope_or_duplicate_hook(monkeypatch):
    from types import SimpleNamespace
    from plugins.session_backend.services import clients

    session = SimpleNamespace(session_id="new", metadata={})
    backend = Mock()
    backend.get_current_session.return_value = session
    backend.owns_session.return_value = True
    backend._session_by_id.return_value = session
    backend.get_agent.return_value = SimpleNamespace(description="build")
    backend._ui_agent = "build"
    backend._is_session_pinned.return_value = False
    client = SimpleNamespace(backend=backend, _background_runner=lambda sid: None, state=lambda name: ("new",))
    scope = Mock(side_effect=AssertionError("ordinary session must not change scope"))
    monkeypatch.setattr(clients, "_prepare_new_session_scope", scope)
    receipt = clients.Client.command(client, "select", "new", session, new_session_setup={
        "default_agent": "build", "previous_sid": "old", "model": {
            "config_id": "conf", "model_name": "qa-default", "provider_name": "QA",
        },
    })
    assert receipt["agent"] == "build"
    assert session.metadata["model"]["model_name"] == "qa-default"
    scope.assert_not_called()
    backend.trigger_session_start_hook.assert_not_called()
    backend.bind_ui_session.assert_called_once_with("new", session)
