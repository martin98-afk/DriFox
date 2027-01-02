from unittest.mock import Mock

from plugins.qt_frontend.dependencies import history_edits, session_projection


def test_archive_rechecks_target_without_index_scan():
    history, done = Mock(), Mock()
    assert history_edits("archive_one_v1", history, "a", lambda sid: True, done)["status"] == "busy"
    history.archive_session_ids_async.assert_not_called()
    assert history_edits("archive_one_v1", history, "a", lambda sid: False, done)["status"] == "accepted"
    history.find_index_by_session_id.assert_not_called()
    request = history.archive_session_ids_async.call_args
    assert request.args == (["a"],)
    request.kwargs["on_done"](["b", "a"])
    done.assert_called_once_with(["a"])


def test_open_rejects_stale_headers_and_released_bodies():
    history = Mock()
    query = "open_history_v1"
    assert history_edits(query, history, "a", {"session_id": "b"})["status"] == "rejected"
    history.prepare_session_open.assert_not_called()
    history.prepare_session_open.return_value = {"session_id": "a", "_messages_released": True}
    assert history_edits(query, history, "a", {})["status"] == "rejected"
    history.prepare_session_open.return_value = {"session_id": "a", "name": "real"}
    result = history_edits(query, history, "a", {"messages": ["old"], "_open_ticket": "old"})
    assert result["messages"] == [] and "_open_ticket" not in result["metadata"]
    assert result["title"] == "real"


def test_window_cursor_and_creation():
    page = session_projection.window_v1
    assert page("a", 9, 3)["start_index"] == 6
    assert page("a", 10, 3, 6)["start_index"] == 3
    assert not page("a", 10, 3, 2)["has_more_before"]
    assert page("a", 2, 3, 6) is None
    assert page("a", 10, 0) is None
    plan = session_projection.creation_v1(
        streaming=True, force_in_place=False, temporary=True, interactive=True, handoff=True
    )
    assert plan == {"version": 1, "draft": True, "temporary": True, "async_allowed": False}
