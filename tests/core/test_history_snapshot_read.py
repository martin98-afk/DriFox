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
@pytest.mark.parametrize("full", [False, True])
def test_dense_read_keeps_tool_extras_position_and_stream_tail(store, monkeypatch, recent, full):  # noqa: F811
    messages = _messages(802)
    conn, head = _snapshot(store, "full", messages)
    assert store.append_stream_part("full", "content", "尚未完成", "model", "config")
    packed = message_log.packed_refs(conn, "full", head)
    assert message_log._read_dense_snapshot(conn, "full", packed, recent, full) is not None
    actual = message_log.read_messages(conn, "full", head, recent, full=full)
    monkeypatch.setattr(message_log, "_read_dense_snapshot", lambda *args: None)
    reference = message_log.read_messages(conn, "full", head, recent, full=full)
    assert actual == reference
    assert actual[-1]["_partial"] and actual[-1]["content"] == "尚未完成"
    for i, row in enumerate(actual[:-1]):
        if i % 2:
            old = i < len(messages) - recent
            assert ("_x_idx" in row) is old
            if old and not full:
                assert "arguments" not in row
                assert row["_x_ref"] == message_log.digest_at(packed, i).hex()
            else:
                assert row["arguments"] == {"index": i}
                assert "_x_ref" not in row


def test_old_revision_and_duplicates_use_independent_objects(store):  # noqa: F811
    messages = _messages(802)
    conn, first = _snapshot(store, "edit", messages)
    messages[0] = {"role": "user", "content": "改过"}
    _, second = _snapshot(store, "edit", messages)
    for head, expected in ((first, "提问 0"), (second, "改过")):
        packed = message_log.packed_refs(conn, "edit", head)
        assert message_log._read_dense_snapshot(conn, "edit", packed, 3) is None
        assert message_log.read_messages(conn, "edit", head, 3, full=True)[0]["content"] == expected
    messages.append(messages[1])
    _, latest = _snapshot(store, "edit", messages)
    rows = message_log.read_messages(conn, "edit", latest, 3, full=True)
    rows[1]["arguments"]["index"] = -1
    assert rows[-1]["arguments"] == {"index": 1}


@pytest.mark.parametrize("full", [False, True])
def test_missing_object_does_not_silently_leave_a_hole(store, full):  # noqa: F811
    conn, head = _snapshot(store, "missing", _messages(450))
    packed = message_log.packed_refs(conn, "missing", head)
    conn.execute(
        "DELETE FROM session_message_objects WHERE session_id=? AND digest=?",
        ("missing", message_log.digest_at(packed, 200)),
    )
    assert message_log._read_dense_snapshot(conn, "missing", packed, 3, full) is None
    with pytest.raises(KeyError):
        message_log.read_messages(conn, "missing", head, 3, full=full)


@pytest.mark.parametrize("keep", [1, 3, 5, 8])
def test_compaction_preserves_repeated_refs_across_batches(store, keep):  # noqa: F811
    original = _messages(802)
    repeated = [original[1]] * 403
    versions = [
        original,
        original[:-2],
        [*repeated, *original[10:]],
        original[4:],
        [*original[4:], *repeated],
    ]
    conn, head = _snapshot(store, "versions", versions[0])
    for version in versions[1:]:
        conn, head = _snapshot(store, "versions", version)
    assert head == len(versions)
    expected = [message_log.replay(conn, "versions", i) for i in range(max(1, head - keep + 1), head + 1)]
    with store._db.atomic_write() as tx:
        message_log.compact_session(tx, "versions", head, keep=keep)
    for i, refs in enumerate(expected, 1):
        assert message_log.replay(conn, "versions", i) == refs
    rows = conn.execute("SELECT digest FROM session_message_objects WHERE session_id='versions'")
    assert {row[0] for row in rows} == set().union(*expected)


def test_compaction_validates_every_revision_before_replacing_history(store):  # noqa: F811
    conn, head = _snapshot(store, "gap", _messages(3))
    with pytest.raises(ValueError, match="缺失"):
        message_log.compact_session(conn, "gap", head + 1, keep=1)
    assert len(message_log.replay(conn, "gap", head)) == 3


@pytest.mark.parametrize("full", [False, True])
def test_dense_repeated_message_across_recent_boundary(store, monkeypatch, full):  # noqa: F811
    original = _messages(802)
    original[798] = original[800] = original[801] = original[1]
    conn, head = _snapshot(store, "same", original)
    packed = message_log.packed_refs(conn, "same", head)
    rows = message_log._read_dense_snapshot(conn, "same", packed, 3, full)
    assert rows is not None
    monkeypatch.setattr(message_log, "_read_dense_snapshot", lambda *args: None)
    assert rows == message_log.read_messages(conn, "same", head, 3, full=full)
    assert rows[798]["_x_idx"] == 798 and ("_x_ref" in rows[798]) is not full
    rows[800]["arguments"]["index"] = -1
    assert rows[801]["arguments"]["index"] == 1


@pytest.mark.parametrize("full", [False, True])
def test_tail_replacement_skips_stale_snapshot_and_reuses_previous_object(store, monkeypatch, full):  # noqa: F811
    original = _messages(802)
    conn, head = _snapshot(store, "tail", original)
    old = message_log.replay(conn, "tail", head)
    original[-1] = original[1]
    _, head = _snapshot(store, "tail", original)
    assert message_log.replay(conn, "tail", head) == [*old[:-1], old[1]]
    monkeypatch.setattr(message_log, "_read_dense_snapshot", lambda *args: pytest.fail("已知存在旧对象"))
    rows = message_log.read_messages(conn, "tail", head, 3, full=full)
    assert rows[-1] == original[1]
    assert ("arguments" in rows[1]) is full


def test_legacy_stream_columns_keep_first_piece_metadata_and_order(store):  # noqa: F811
    conn, head = _snapshot(store, "tail", _messages(4))
    assert message_log._read_partial(conn, "tail", head) is None
    chunks = [("note", "旧"), ("content", "甲"), ("reasoning_content", "思"), ("note", "列"), ("content", "乙")]
    conn.executemany(
        """INSERT INTO session_stream_parts(session_id,revision,field,piece,stamp,model,config)
           VALUES(?,?,?,?,?,?,?)""",
        [
            ("tail", head, field, piece, f"2026-09-11 13:15:0{i}.555", f"model-{i}", f"config-{i}")
            for i, (field, piece) in enumerate(chunks)
        ],
    )
    assert message_log._read_partial(conn, "tail", head) == {
        "role": "assistant",
        "content": "甲乙",
        "reasoning_content": "思",
        "note": "旧列",
        "_partial": True,
        "timestamp": "2026-09-11 13:15:00",
        "model_name": "model-0",
        "config_id": "config-0",
    }
