import pytest

from plugins.qt_frontend.dependencies import window_actions


def test_queue_session_scope_and_order():
    entries = [{"session_id": sid, "id": "same", "text": "private"} for sid in ("a", "b", "b")]
    assert window_actions.queue_view_v1(entries, "b", message_id="same") == {
        "version": 1, "session_id": "b", "positions": [1, 2],
    }
    assert not window_actions.take_draft_v1(entries, "b", "a", background=False)
    assert not window_actions.take_draft_v1(entries, "a", "a", background=True)
    first = entries[1]
    result = window_actions.take_draft_v1(entries, "b", "a", background=True)
    assert result["index"] == 1 and result["entry"] is first
    assert window_actions.discard_drafts_v1(entries, "b")["removed"] == 1
    assert [entry["session_id"] for entry in entries] == ["a"]


@pytest.mark.parametrize("state", ["submitting", "queued", "failed"])
def test_draft_does_not_skip_receipt_or_replay(state):
    entries = [{"session_id": "a"}, {"session_id": "a", "state": state}, {"session_id": "b"}]
    assert not window_actions.take_draft_v1(entries, "a", "a", background=False)
    assert window_actions.take_draft_v1(entries, "b", "a", background=True)
    assert len(entries) == 2
