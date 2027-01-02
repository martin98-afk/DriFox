"""Session-scoped inbox commands, event placement and Qt retry callbacks."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.session_backend.core.conversation.subagent_quote import public_delivery
from plugins.session_backend.services import team_inbox


@pytest.fixture
def worker(fresh_tm):
    fresh_tm.join_team("s", "leader", run_id="one")
    fresh_tm.join_team("other", "review", run_id="two")
    state = {"queued": 0}
    return SimpleNamespace(
        _ui_session_id="s",
        owns_session=lambda sid: sid == "s",
        get_current_session=lambda: SimpleNamespace(session_id="s"),
        _service_instance=lambda: SimpleNamespace(snapshot=lambda sid: state),
        team_delivery_failures=lambda: ["other"],
        retry_team_delivery=Mock(return_value=True),
    )


def test_scope_and_retry(worker, fresh_tm):
    for fn, args in ((team_inbox.activity, ("two", "idle")), (team_inbox.retry, ("two",)), (team_inbox.inbox, ())):
        with pytest.raises(PermissionError):
            fn(worker, "other", *args)
    assert not team_inbox.activity(worker, "s", "two", "thinking")["applied"]
    assert fresh_tm.get_member_runtime_status("s") == "idle"
    assert team_inbox.activity(worker, "s", "one", "thinking")["applied"]
    assert fresh_tm.get_member_runtime_status("s") == "busy"
    assert "other" not in json.dumps(team_inbox.inbox(worker, "s"))
    worker.team_delivery_failures = lambda: ["s"]
    assert team_inbox.retry(worker, "s", "two")["action"] == "stale"
    state = worker._service_instance().snapshot("s")
    state["queued"] = 1
    assert team_inbox.retry(worker, "s", "one")["action"] == "stale"
    worker.retry_team_delivery.assert_not_called()
    state["queued"] = 0
    assert team_inbox.retry(worker, "s", "one")["action"] == "retry"
    worker.retry_team_delivery.assert_called_once_with("s")


@pytest.mark.parametrize("changed", ["session", "card", "run", "error", "retry", "continue"])
def test_error_card_retry(changed):
    from plugins.qt_frontend.widgets.conversation.session_events_mixin import SessionEventsMixin

    submit = Mock()
    host = SimpleNamespace(
        backend=SimpleNamespace(submit_team_retry=submit),
        _is_streaming=False,
        _current_session_id="s",
        _team_run_id="one",
        _on_send_clicked=Mock(),
    )
    for _ in range(2):
        SessionEventsMixin._on_error_retry_requested(host)
    submit.assert_called_once()
    sid, run, callback = submit.call_args.args
    assert (sid, run) == ("s", "one")
    if changed == "session":
        host._current_session_id = "other"
    if changed == "card":
        host._current_assistant_card = object()
    if changed == "run":
        host._team_run_id = "two"
    for _ in range(2):
        callback({"version": 1, "action": "retry" if changed == "retry" else "continue", "session_id": "s"},
                 RuntimeError() if changed == "error" else None)
    if changed == "continue":
        host._on_send_clicked.assert_called_once_with(user_text="继续当前任务", preserve_input=True)
    else:
        host._on_send_clicked.assert_not_called()


@pytest.mark.parametrize(("extra", "placement"), [
    ({}, "inline"), ({"pending": True}, "pending"), ({"starts_reply": True}, "start"), ({"reply_group": "g"}, "group"),
])
def test_message_projection(extra, placement):
    message = {"_delivery_id": "m", "_hook_event": "SubAgentMessage",
               "_subagent_mail": {"body": "<think>private</think>ok", **extra}}
    event = public_delivery(message)
    assert event["placement"] == placement and event["version"] == 1
    assert "private" not in json.dumps(event)
    assert public_delivery(message, queued=True)["placement"] == "pending"
