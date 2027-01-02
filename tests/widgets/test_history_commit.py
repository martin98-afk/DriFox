"""历史提交只使用后端权威正文、会话团队身份和实际保存回执。"""

import json
from unittest.mock import Mock

import pytest

from plugins.session_backend import dependencies
from plugins.session_backend.services import session_actions
from tests.widgets.test_message_card_renderer_pid import _window, history  # noqa: F401


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("connection", ["offline", "shared", "mirror"])
def test_close_failure_can_retry_without_losing_draft(history, monkeypatch, connection, asynchronous):
    window = _window(history, "retry")
    if connection == "shared":
        window.session_manager.get_current_session = window.backend.get_current_session
    draft = window.session_manager.get_current_session()
    draft.pin_on_first_save = True
    if connection == "offline":
        window.backend = None
    notify = window._notify_history_data_changed = Mock()
    flush = "flush_pending_async" if asynchronous else "flush"
    mode = "async" if asynchronous else "sync"
    with monkeypatch.context() as patch:
        patch.setattr(history, flush, Mock(side_effect=OSError("disk")))
        with pytest.raises(OSError, match="disk"):
            window._auto_save_current_session(mode)
    assert window._session_dirty and draft.pin_on_first_save
    notify.assert_not_called()
    window._auto_save_current_session(mode)
    assert not window._session_dirty
    assert draft.pin_on_first_save is (connection == "offline")
    notify.assert_called_once()
    assert history.get_session_header("retry")["message_count"] == 1


@pytest.mark.parametrize("failure", [LookupError("stale"), RuntimeError("offline"), ("other", True)])
def test_bad_receipt_never_falls_back_to_local(history, failure):
    window = _window(history, "active")
    draft = window.session_manager.get_current_session()
    draft.pin_on_first_save = True
    window._notify_history_data_changed = Mock()

    class Client:
        def persist_session(self, sid, **kwargs):
            assert "team_members" not in kwargs
            if isinstance(failure, Exception):
                raise failure
            return failure

    window.backend = Client()
    with pytest.raises(OSError):
        window._auto_save_current_session()
    assert window._session_dirty and draft.pin_on_first_save
    assert history.get_session_header("active") is None
    window._notify_history_data_changed.assert_not_called()


def test_authority_snapshot_and_pin_are_bound_to_source(history, monkeypatch):
    window = _window(history, "member")
    session = window.backend.get_current_session()
    session.metadata["team"] = {"run_id": "actual", "name": "开发", "agent": "build"}
    session.pin_on_first_save = True
    manager = Mock()
    members = [{"window_id": "member", "agent_name": "开发"}]
    manager.get_team_member_snapshot.return_value = members
    monkeypatch.setattr(dependencies, "teams", lambda: manager)
    with pytest.raises(LookupError):
        session_actions.persist(window.backend, "someone-else")
    manager.get_team_member_snapshot.assert_not_called()
    # 旧客户端仍可携带快照。存储只采信当前会话所绑定团队的成员。
    assert session_actions.persist(window.backend, "member", team_members='[{"window_id":"foreign"}]') == ("member", True)
    manager.get_team_member_snapshot.assert_called_once_with(run_id="actual")
    header = history.get_session_header("member")
    assert json.loads(header["team_members"]) == members
    assert header["pinned"] and not session.pin_on_first_save
    assert history.set_session_pinned("member", False)
    manager.get_team_member_snapshot.side_effect = RuntimeError("offline")
    session.add_user_message("再问")
    assert session_actions.persist(window.backend, "member") == ("member", False)
    header = history.get_session_header("member")
    assert json.loads(header["team_members"]) == members
    assert not header["pinned"]
