"""主窗口的延迟模型恢复、工具参数生命周期和会话保存。"""

import weakref
from types import SimpleNamespace

import pytest

from plugins.qt_frontend.main_widget import OpenAIChatToolWindow


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("Vendor : team:v2", ("team:v2", "Vendor", "")),
        ("  model-a ", ("model-a", "", "")),
    ],
)
def test_restore_profile_before_providers_are_ready(query, expected):
    window = SimpleNamespace(_valid_configs={}, _team_model_for_profile=lambda name: query)
    session = SimpleNamespace(metadata={"team_model_profile": "test"})
    OpenAIChatToolWindow._follow_session_meta_model(window, session)
    assert window._pending_model_restore == expected


def test_window_does_not_keep_last_tool_parameters():
    class Payload(dict):
        pass

    window = SimpleNamespace(_current_assistant_card=None, _exclusive_ui_modes={"progress"})
    payload = Payload(content="large" * 10000)
    ref = weakref.ref(payload)
    OpenAIChatToolWindow._on_tool_call_started(window, "call", "render", payload)
    del payload
    assert ref() is None


def _offline_window(sid):
    from unittest.mock import Mock

    session = SimpleNamespace(
        session_id=sid,
        messages=[{"role": "user", "content": "first"}],
        topic_summary="edited",
        user_edited_title=True,
        pin_on_first_save=True,
        originating_project="original",
        api_usage_dict=lambda: {"last_api_prompt_tokens": 19},
        metadata={"k": 1, "_transient": "skip"},
        system_prompt="test prompt",
        compaction_state={"k": 3},
        compaction_cache={"c": 2},
    )
    window = SimpleNamespace(
        session_manager=SimpleNamespace(get_current_session=lambda: session),
        _session_has_history_to_save=lambda current: current is session,
        _persist_authority=lambda *args, **kw: None,
        _current_provider_name=None,
        _last_known_worktree="cached",
        _current_project="other",
        _current_session_id="previous",
        _get_current_worktree_path=Mock(return_value="live"),
        _team_kwargs_for_session=Mock(return_value={"team_run_id": "team"}),
        _session_dirty=True,
        _update_node_preview=Mock(),
        _notify_history_data_changed=Mock(),
        history_manager=Mock(),
    )
    return window, session


def _save(window, session, closing):
    if closing:
        return OpenAIChatToolWindow._auto_save_current_session(window, flush_mode="async")
    return OpenAIChatToolWindow._write_session_history(window, session)


@pytest.mark.parametrize("closing", [True, False])
@pytest.mark.parametrize("existing", [True, False])
def test_local_history_write_keeps_session_identity_and_snapshot(closing, existing):
    window, session = _offline_window("current")
    history = window.history_manager
    history.update_session_by_id.return_value = existing
    history.flush_pending_async.return_value = "current"
    assert _save(window, session, closing) == ("current" if closing else True)
    args, data = history.update_session_by_id.call_args
    assert args[0] == window._current_session_id == "current"
    assert args[1] == session.messages
    assert (args[1] is session.messages) is closing
    assert data == {
        "worktree_path": "cached" if closing else "live",
        "team_run_id": "team",
        "last_api_prompt_tokens": 19,
        "compaction_state": session.compaction_state,
        "compaction_cache": session.compaction_cache,
        "system_prompt": session.system_prompt,
        "metadata": {"k": 1},
    }
    assert not window._session_dirty
    assert window._get_current_worktree_path.call_count == int(not closing)
    assert history.flush_pending_async.call_count == int(closing)
    history.flush.assert_not_called()
    if existing:
        history.save_session.assert_not_called()
        assert history.set_session_pinned.call_count == int(not closing)
    else:
        new_args, new = history.save_session.call_args
        assert new_args[0] == session.messages
        assert new.pop("session_id") == "current"
        assert new.pop("project") == "original"
        assert new.pop("title") == "edited"
        assert new.pop("user_edited_title")
        assert new.pop("pinned", False) is (not closing)
        assert new == data
    window._notify_history_data_changed.assert_called_once_with()


@pytest.mark.parametrize("closing", [True, False])
def test_local_history_rejection_keeps_dirty_state_and_pin(closing):
    window, session = _offline_window("archive")
    history = window.history_manager
    history.update_session_by_id.return_value = False
    history.save_session.return_value = False
    assert not _save(window, session, closing)
    assert window._session_dirty and session.pin_on_first_save
    window._notify_history_data_changed.assert_not_called()
    history.flush_pending_async.assert_not_called()


@pytest.mark.parametrize("closing", [True, False])
def test_new_local_session_never_updates_previous_session(closing):
    window, session = _offline_window(None)
    history = window.history_manager
    _save(window, session, closing)
    history.update_session_by_id.assert_not_called()
    assert history.save_session.call_args.kwargs["session_id"] is None


def test_unsaved_local_history_reports_failure_until_the_write_succeeds():
    from unittest.mock import Mock

    window, session = _offline_window("active")
    history = window.history_manager
    history.update_session_by_id.return_value = False
    history.save_session.side_effect = [False, True]
    window._write_session_history = OpenAIChatToolWindow._write_session_history.__get__(window)
    window._report_history_write_failure = Mock()
    window._history_write_warning = True
    OpenAIChatToolWindow._save_current_session_to_history(window)
    window._report_history_write_failure.assert_called_once()
    assert window._history_write_warning and window._session_dirty
    assert session.pin_on_first_save
    OpenAIChatToolWindow._save_current_session_to_history(window)
    assert not window._history_write_warning and not window._session_dirty
    assert not session.pin_on_first_save


def test_history_protocol_excludes_temporary_rows_from_persistence():
    from plugins.qt_frontend.dependencies import history_edits

    window, session = _offline_window("draft")
    session.is_temp = True
    assert history_edits("save_decision", session) == "skip"
    assert not history_edits(
        "save_local", window.history_manager, session, current_project="p", worktree="", team={}, closing=False
    )
    assert not window.history_manager.mock_calls
    other = SimpleNamespace(session_id="normal", messages=session.messages, is_temp=False)
    rows = history_edits("temporary_rows", [session, session, other])
    assert [row["session_id"] for row in rows] == ["draft"]
    assert "messages" not in rows[0]
