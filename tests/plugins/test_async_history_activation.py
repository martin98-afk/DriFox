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


def test_workspace_activation_does_not_promote_session_worktree_to_project_root(tmp_path, monkeypatch):
    from plugins.session_backend import dependencies
    from plugins.session_backend.services.clients import _activation_workspace

    main = tmp_path / "main"
    tree = tmp_path / "tree"
    main.mkdir()
    tree.mkdir()
    (tree / ".git").write_text("gitdir: fixture")
    detector = SimpleNamespace(
        is_valid_worktree_link=lambda path: path == str(tree),
        resolve_workdir_or_main=lambda path: path,
        detect_git=lambda path: path,
        is_worktree=lambda path: path == str(tree),
        get_main_repo_path=lambda path: str(main),
    )
    monkeypatch.setattr(dependencies, "git_worktree", SimpleNamespace(GitWorktreeDetector=detector))
    memory = Mock()
    backend = SimpleNamespace(memory_manager=memory, current_project="default", tool_resources=Mock())
    assert _activation_workspace(backend, {"project": "P", "worktree_path": str(tree)}, str(main)) == (
        str(tree), str(tree), False
    )
    memory.assert_not_called()
    assert _activation_workspace(backend, {"project": "P"}, str(tree)) == (str(main), "", True)


def test_workspace_activation_rejects_directory_outside_default_root(tmp_path, monkeypatch):
    import pytest
    from plugins.session_backend import dependencies
    from plugins.session_backend.services.clients import _activation_workspace

    monkeypatch.setattr(dependencies, "git_worktree", SimpleNamespace(GitWorktreeDetector=Mock()))
    monkeypatch.setattr(dependencies, "base_paths", SimpleNamespace(get_default_workspaces_dir=lambda _: str(tmp_path)))
    monkeypatch.setattr(
        dependencies, "base_settings", lambda: SimpleNamespace(default_workspaces_dir=SimpleNamespace(value=""))
    )
    backend = SimpleNamespace(memory_manager=None, current_project="default", tool_resources=Mock())
    with pytest.raises(ValueError, match="无效的项目目录"):
        _activation_workspace(backend, {"project": "../outside"}, None)
    assert _activation_workspace(backend, {"project": "P"}, None) == (str(tmp_path / "P"), "", True)


def test_kept_running_retirement_rechecks_when_activity_changes():
    from plugins.qt_frontend.widgets.conversation.message_batches_mixin import MessageBatchMixin

    callbacks = []
    entry = {"running": True}
    class Host:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)

    host = Host(
        _kept_session_tabs={"sid": entry},
        backend=SimpleNamespace(query_history_pinned=lambda sid, done: callbacks.append(done)),
        _load_tab_keep_secs=lambda: 0,
        _expire_kept_session=Mock(),
    )
    host._retire_kept_running_if_idle = lambda sid, **kw: MessageBatchMixin._retire_kept_running_if_idle(host, sid, **kw)
    host._retire_kept_running_if_idle("sid")
    assert len(callbacks) == 1
    entry["activity_revision"] = 1
    callbacks[0](False, None)
    host._expire_kept_session.assert_not_called()
    assert len(callbacks) == 2
    callbacks[1](True, None)
    host._expire_kept_session.assert_not_called()
    host._retire_kept_running_if_idle("sid")
    callbacks[2](False, None)
    host._expire_kept_session.assert_called_once_with("sid")


def test_default_project_resolution_never_reuses_temporary_directory(tmp_path, monkeypatch):
    from plugins.session_backend import dependencies
    from plugins.session_backend.services.clients import _activation_workspace

    temp = tmp_path / "tmp-session"
    temp.mkdir()
    detector = SimpleNamespace(
        resolve_workdir_or_main=lambda path: path,
        detect_git=lambda path: None,
    )
    monkeypatch.setattr(dependencies, "git_worktree", SimpleNamespace(GitWorktreeDetector=detector))
    monkeypatch.setattr(dependencies, "base_paths", SimpleNamespace(get_default_workspaces_dir=lambda _: str(tmp_path)))
    monkeypatch.setattr(
        dependencies, "base_settings", lambda: SimpleNamespace(default_workspaces_dir=SimpleNamespace(value=""))
    )
    backend = SimpleNamespace(memory_manager=None, current_project="P", tool_resources=SimpleNamespace(get_workdir=lambda: str(temp)))
    assert _activation_workspace(backend, {"project": "P"}, None, previous_temp=True) == (
        str(tmp_path / "P"), "", True
    )


def test_team_watcher_uses_async_capability_receipt(monkeypatch):
    from concurrent.futures import Future
    from plugins.session_service import connection

    views = SessionViews()
    remote = Mock(side_effect=AssertionError("sync transport must not be called"))
    views.clients["t"] = {"exchange": remote}
    views.views["t"] = {}
    views.versions["t"] = 1
    done = Mock()
    rows = [("/mail/one", "one", ["m1"])]
    monkeypatch.setattr(views, "_accept", Mock(return_value=rows))
    calls = []
    monkeypatch.setattr(connection, "submit", lambda op, callback, **kw: calls.append((op, callback, kw)))
    views.command("t", "query_team_watch", done, ["/mail/old"])
    op, cb, kw = calls.pop()
    assert op is remote and kw["kind"] == "state" and kw["name"] == "team_watch_snapshot"
    assert kw["args"] == [["/mail/old"]]
    future = Future()
    future.set_result((rows, None, None))
    cb(future)
    done.assert_called_once_with(rows, None)
    remote.assert_not_called()
