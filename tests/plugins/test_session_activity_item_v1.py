import json

from plugins.session_service.connection import activity


def test_activity_item_scope_and_fields():
    project = activity("item_v1")
    row = dict(session_id="a", state="waiting_answer", title="A", error="internal", request_id="private")
    assert project("b", row) is None
    assert project("", None) is None
    assert project("a", dict(row, state="unknown")) is None
    item = json.loads(json.dumps(project("a", row)))
    assert item == {
        "version": 1, "session_id": "a", "removed": False, "state": "waiting_answer",
        "indicator": "question", "retain_unread": True, "title": "A", "project": "", "seq": 0,
    }
    assert not project("a", dict(row, state="error"))["retain_unread"]
    assert project("a", None) == {"version": 1, "session_id": "a", "removed": True}
