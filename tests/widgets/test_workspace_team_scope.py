from types import SimpleNamespace

from plugins.qt_frontend.widgets.workspace_page_host import WorkspacePageHost


def make_host(monkeypatch):
    from plugins.qt_frontend import dependencies

    def no_sync():
        raise AssertionError("team scope must not read the team manager on Qt")

    monkeypatch.setattr(dependencies, "teams", no_sync)
    requests = []
    refreshes = []
    view = SimpleNamespace(
        _current_session_id="first",
        backend=SimpleNamespace(query_workspace_team_scope=lambda sid, done: requests.append((sid, done))),
    )
    pages = WorkspacePageHost()
    pages._tab_window = SimpleNamespace(
        get_current_window=lambda: view,
        _sync_plugin_titlebar_tabs=lambda: refreshes.append(pages.team_scope()),
    )
    return pages, view, requests, refreshes


def test_scope_uses_activation_and_remembers_known_ordinary_session(monkeypatch):
    pages, view, requests, refreshes = make_host(monkeypatch)
    view._activation_team_scope = ("first", None)
    assert pages.team_scope() is None
    del view._activation_team_scope
    assert pages.team_scope() is None
    assert not requests
    assert not refreshes


def test_scope_deduplicates_queries_and_discards_late_replies(monkeypatch):
    pages, view, requests, refreshes = make_host(monkeypatch)
    assert pages.team_scope() is None
    assert pages.team_scope() is None
    view._current_session_id = "second"
    assert pages.team_scope() is None
    view._current_session_id = "first"
    assert pages.team_scope() is None
    assert [sid for sid, _ in requests] == ["first", "second", "first"]
    requests[0][1]("old-team", None)
    requests[1][1]("other-team", None)
    assert not refreshes
    requests[2][1](None, None)
    assert refreshes == [None]
    assert pages.team_scope() is None
    assert len(requests) == 3


def test_membership_change_invalidates_pending_scope_and_restores_team_page(monkeypatch):
    pages, view, requests, refreshes = make_host(monkeypatch)
    assert pages.team_scope() is None
    pages.invalidate_team_scope("first")
    pages._team_views["first"] = ("board", "", {})
    shown = []
    monkeypatch.setattr(pages, "show_page", shown.append)
    pages.restore_team_view("first")
    requests[0][1]("old-team", None)
    assert not shown and not refreshes
    assert [sid for sid, _ in requests] == ["first", "first"]
    requests[1][1]("", None)
    assert shown == ["board"]
    assert refreshes == [""]
    assert pages.team_scope() == ""


def test_failed_scope_query_can_retry_without_losing_saved_page(monkeypatch):
    pages, _, requests, refreshes = make_host(monkeypatch)
    pages._team_views["first"] = ("board", "run", {})
    shown = []
    monkeypatch.setattr(pages, "show_page", shown.append)
    pages.restore_team_view("first")
    requests[0][1](None, RuntimeError("disconnected"))
    assert not refreshes and not shown
    assert pages.team_scope() is None
    requests[1][1]("run", None)
    assert refreshes == ["run"] and shown == ["board"]


def test_unknown_scope_parks_other_session_without_discarding_its_own_page(monkeypatch):
    pages, view, requests, _ = make_host(monkeypatch)
    view._current_session_id = "second"
    page = object()
    info = SimpleNamespace(metadata={"team_only": True})
    context = {"window_id": "second", "team_run_id": "run"}
    pages._parked[("board", "second", "run")] = (info, page, context)
    disposed = []
    monkeypatch.setattr(pages, "_discard_widget", disposed.append)
    pages.sync_team_pages(pages.team_scope())
    assert not disposed
    requests[0][1](None, None)
    pages.sync_team_pages(pages.team_scope())
    assert disposed == [page]
