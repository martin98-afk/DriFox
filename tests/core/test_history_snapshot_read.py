"""完整日志批量读取必须与旧的分批按键回读完全一致。"""

import pytest

from plugins.session_storage.store import message_log
from tests.core.test_message_log import store  # noqa: F401


def _snapshot(store, sid, messages):
    assert store.save_session({"session_id": sid, "messages": messages})
    conn = store._db._conn
    head = message_log.revision(conn.execute("SELECT messages FROM sessions WHERE session_id=?", (sid,)).fetchone()[0])
    return conn, head


def _messages(count):
    return [
        {"role": "tool", "content": f"结果 {i}", "tool_call_id": str(i), "arguments": {"index": i}}
        if i % 2
        else {"role": "user", "content": f"提问 {i}"}
        for i in range(count)
    ]


@pytest.mark.parametrize("recent", [0, 3, 900])
def test_dense_read_keeps_tool_extras_position_and_stream_tail(store, monkeypatch, recent):  # noqa: F811
    messages = _messages(802)
    conn, head = _snapshot(store, "full", messages)
    assert store.append_stream_part("full", "content", "尚未完成", "model", "config")
    refs = message_log.replay(conn, "full", head)
    assert message_log._read_dense_snapshot(conn, "full", refs, recent) is not None
    actual = message_log.read_messages(conn, "full", head, recent, full=True)
    monkeypatch.setattr(message_log, "_read_dense_snapshot", lambda *args: None)
    reference = message_log.read_messages(conn, "full", head, recent, full=True)
    assert actual == reference
    assert actual[-1]["_partial"] and actual[-1]["content"] == "尚未完成"
    for i, row in enumerate(actual[:-1]):
        if i % 2:
            assert row["arguments"] == {"index": i}
            assert ("_x_idx" in row) is (i < len(messages) - recent)
            assert "_x_ref" not in row


def test_old_revision_and_duplicates_use_independent_objects(store):  # noqa: F811
    messages = _messages(802)
    conn, first = _snapshot(store, "edit", messages)
    messages[0] = {"role": "user", "content": "改过"}
    _, second = _snapshot(store, "edit", messages)
    for head, expected in ((first, "提问 0"), (second, "改过")):
        refs = message_log.replay(conn, "edit", head)
        assert message_log._read_dense_snapshot(conn, "edit", refs, 3) is None
        assert message_log.read_messages(conn, "edit", head, 3, full=True)[0]["content"] == expected
    messages.append(messages[1])
    _, latest = _snapshot(store, "edit", messages)
    rows = message_log.read_messages(conn, "edit", latest, 3, full=True)
    rows[1]["arguments"]["index"] = -1
    assert rows[-1]["arguments"] == {"index": 1}


def test_missing_object_does_not_silently_leave_a_hole(store):  # noqa: F811
    conn, head = _snapshot(store, "missing", _messages(450))
    refs = message_log.replay(conn, "missing", head)
    conn.execute("DELETE FROM session_message_objects WHERE session_id=? AND digest=?", ("missing", refs[200]))
    assert message_log._read_dense_snapshot(conn, "missing", refs, 3) is None
    with pytest.raises(KeyError):
        message_log.read_messages(conn, "missing", head, 3, full=True)
