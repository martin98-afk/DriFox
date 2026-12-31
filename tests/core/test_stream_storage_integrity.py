"""旧片段重试期间，另一个写入者改变同一会话。使用两条独立 SQLite 连接。"""

import sqlite3

import pytest

from plugins.storage_backend.store import message_log
from plugins.storage_backend.store.session_store import SessionStore
from plugins.storage_backend.utils.db_manager import DatabaseManager
from tests.core.test_message_log import history, store as store
from tests.core.test_session_extras import _msg, _session


@pytest.mark.parametrize("exit_recovery", [False, True])
@pytest.mark.parametrize("operation", ["same", "rename", "replace", "clear", "recreate"])
def test_retry_binding(store, tmp_path, monkeypatch, operation, exit_recovery):
    hm = history(store, monkeypatch, tmp_path)
    monkeypatch.setattr(hm, "_retry_later", lambda: None)
    sid = "review"
    first = {"role": "user", "content": "问题 A", "_turn_id": "A"}
    assert hm.save_session([first], session_id=sid)
    locker = sqlite3.connect(store._db_path)
    try:
        store._db._conn.execute("PRAGMA busy_timeout=1")
        locker.execute("BEGIN IMMEDIATE")
        assert not hm.append_stream_part(sid, "content", "仅属于 A 的回答", "", "")
    finally:
        locker.close()
        store._db._conn.execute("PRAGMA busy_timeout=5000")
    assert hm._failed_parts[sid]
    if operation == "replace":
        # 模拟补写前热更新，旧实例还没有新字段。
        hm.__dict__.pop("_stream_versions")

    with monkeypatch.context() as patch:
        patch.setattr(SessionStore, "_instance", None)
        patch.setattr(DatabaseManager, "_instance", None)
        other = SessionStore(str(tmp_path))
        try:
            assert other._db._conn is not store._db._conn
            assert other.get_full_messages(sid)[0]["content"] == "问题 A"
            if operation == "rename":
                assert other.session_repo.rename_session(sid, "新标题", manual=True)
            elif operation == "recreate":
                assert other.delete_session(sid)
                assert other.save_session(dict(session_id=sid, title="新会话", messages=[first]))
            elif operation in ("replace", "clear"):
                messages = [{"role": "user", "content": "问题 B", "_turn_id": "B"}]
                if operation == "clear":
                    messages = []
                assert other.save_session(dict(session_id=sid, title="新会话", messages=messages))
        finally:
            other.close()

    conflict = operation in ("replace", "clear", "recreate")
    if exit_recovery:
        store._backup_pending(hm.pending_for_exit(store))
        store.close()
        reopened = SessionStore(str(tmp_path))
        try:
            assert bool(list((tmp_path / "pending-sessions").glob("*.conflict"))) == conflict
            db_path = reopened._db_path
        finally:
            reopened.close()
    else:
        db_path = store._db_path
        hm._retry_failed_writes()
        assert not hm._failed_parts
        hm._retry_failed_writes()
        if conflict:
            assert not hm.append_stream_part(sid, "content", "过时追加", "", "")

    with sqlite3.connect(db_path) as reader:
        raw = reader.execute("SELECT messages FROM sessions WHERE session_id=?", (sid,)).fetchone()[0]
        rows = message_log.read_messages(reader, sid, message_log.revision(raw), 0, full=True)
    actual = [r["content"] for r in rows]
    expected = {"replace": ["问题 B"], "clear": [], "recreate": ["问题 A"]}.get(
        operation, ["问题 A", "仅属于 A 的回答"]
    )
    assert actual == expected, (actual, hm._failed_parts)


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize(
    "field,value",
    [("content", "更新正文"), ("diff", "新差异"), ("arguments", {"path": "b.py"}), ("diff", ""), ("arguments", {})],
)
def test_light_fields_preserve_other_values(store, field, value, legacy):
    original = _msg("tool", "ok", name="edit", tool_call_id="call", arguments={"path": "a.py"}, diff="old")
    messages = [original, original] + [_msg("user", str(i)) for i in range(5)]
    assert store.save_session(_session("s", messages))
    light = store.get_session("s")["messages"]
    assert light[0]["_x_ref"] == light[1]["_x_ref"]
    assert "diff" not in light[0] and "arguments" not in light[0]
    if legacy:
        light[0].pop("_x_ref")
    light[0][field] = value
    before = dict(light[0])
    assert store.save_session(_session("s", light))
    assert light[0] == before
    saved = store.get_full_messages("s")
    for row, expected in zip(saved[:2], [dict(original, **{field: value}), original], strict=True):
        assert {k: v for k, v in row.items() if k not in ("_x_idx", "_x_ref")} == expected


@pytest.mark.parametrize("operation", ["replace", "edit", "move", "commit", "change_question"])
@pytest.mark.parametrize("queued", [False, True])
def test_pending_interjection_change(store, monkeypatch, tmp_path, operation, queued):
    hm = history(store, monkeypatch, tmp_path)
    monkeypatch.setattr(hm, "_retry_later", lambda: None)
    question = _msg("user", "首问", _turn_id="q")
    first = _msg("user", "插话 A", _turn_id="a", _interject_pending=True)
    assert hm.save_session([question, first], session_id="s")
    assert hm.append_stream_part("s", "content", "开头", "", "")
    with monkeypatch.context() as patch:
        if queued:
            patch.setattr(store, "append_stream_part", lambda *args: False)
        assert hm.append_stream_part("s", "content", "后续", "", "") is not queued
    second = dict(first, content="插话 B", _turn_id="a" if operation == "edit" else "b")
    messages = [question, second]
    if operation == "move":
        messages = [second, question]
    elif operation == "commit":
        messages = [question, _msg("assistant", "完整答案")]
    elif operation == "change_question":
        messages = [dict(question, content="新问题"), second]
    assert hm.update_session_by_id("s", messages)
    assert hm.flush_for_exit()
    rows = store.get_full_messages("s")
    partial = [r["content"] for r in rows if r.get("_partial")]
    assert partial == ([] if operation in ("commit", "change_question") else ["开头后续"])


def test_local_clear_rejects_late_stream_and_allows_next_question(store, tmp_path, monkeypatch):
    hm = history(store, monkeypatch, tmp_path)
    assert hm.save_session([_msg("user", "问题 A")], session_id="s")
    assert hm.append_stream_part("s", "content", "回答 A", "", "")
    assert hm.save_cleared_session("s")
    assert not hm.append_stream_part("s", "content", "迟到的 A", "", "")
    assert store.get_full_messages("s") == []
    assert hm.save_session([_msg("user", "问题 B")], session_id="s")
    assert hm.append_stream_part("s", "content", "回答 B", "", "")
    assert [row["content"] for row in store.get_full_messages("s")] == ["问题 B", "回答 B"]


def test_stale_exit_record_conflicts_instead_of_repeating_on_each_restart(store, tmp_path, monkeypatch):
    hm = history(store, monkeypatch, tmp_path)
    monkeypatch.setattr(hm, "_retry_later", lambda: None)
    assert hm.save_session([_msg("user", "问题 A")], session_id="s")
    with monkeypatch.context() as patch:
        patch.setattr(store, "save_session", lambda *_: False)
        with pytest.raises(OSError):
            hm.update_session_by_id("s", [_msg("user", "问题 A"), _msg("assistant", "旧回答")])
    assert store.save_session(_session("s", [_msg("user", "新问题")]))
    store._backup_pending(hm.pending_for_exit(store))
    store.close()
    reopened = SessionStore(str(tmp_path))
    try:
        assert [row["content"] for row in reopened.get_full_messages("s")] == ["新问题"]
        directory = tmp_path / "pending-sessions"
        assert not list(directory.glob("*.pending"))
        assert len(list(directory.glob("*.conflict"))) == 1
    finally:
        reopened.close()
