"""旧片段重试期间，另一个写入者改变同一会话。使用两条独立 SQLite 连接。"""

import sqlite3
from contextlib import closing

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


@pytest.mark.parametrize("kind", ["stream", "snapshot"])
def test_shutdown_twice_recovers_the_last_complete_pending_update(store, tmp_path, monkeypatch, kind):
    """桌面退出先请求提交，执行进程停止时再提交一次。模拟两次之间仍有追加。"""
    from pathlib import Path

    hm = history(store, monkeypatch, tmp_path)
    monkeypatch.setattr(type(hm), "_instance", hm)
    monkeypatch.setattr(hm, "_retry_later", lambda: None)
    sid = "busy"
    question = _msg("user", "问题")
    assert hm.save_session([question], session_id=sid)
    directory = tmp_path / "pending-sessions"
    first = set()
    locker = sqlite3.connect(store._db_path)
    try:
        store._db._conn.execute("PRAGMA busy_timeout=1")
        locker.execute("BEGIN IMMEDIATE")
        for index, suffix in enumerate(["开头", "结尾"]):
            if kind == "stream":
                assert not hm.append_stream_part(sid, "content", suffix, "m", "")
            else:
                reply = _msg("assistant", "开头" if index == 0 else "开头结尾")
                with pytest.raises(OSError):
                    hm.update_session_by_id(sid, [question, reply])
            assert not SessionStore.mark_clean_shutdown(write_marker=bool(index))
            assert not (tmp_path / "clean_shutdown.flag").exists()
            if index == 0:
                first = set(directory.glob("*.pending"))
                assert len(first) == 1
    finally:
        locker.close()
    store.close()
    glob = Path.glob

    def oldest_first(self, pattern, *args, **kwargs):
        files = glob(self, pattern, *args, **kwargs)
        if self == directory and pattern == "*.pending":
            return iter(sorted(files, key=lambda p: p not in first))
        return files

    monkeypatch.setattr(Path, "glob", oldest_first)
    reopened = SessionStore(str(tmp_path))
    try:
        assert [row["content"] for row in reopened.get_full_messages(sid)] == ["问题", "开头结尾"]
        assert not list(directory.glob("*.pending"))
    finally:
        reopened.close()


def test_shutdown_backup_cannot_duplicate_a_fragment_already_retried(store, tmp_path, monkeypatch):
    hm = history(store, monkeypatch, tmp_path)
    monkeypatch.setattr(hm, "_retry_later", lambda: None)
    assert hm.save_session([_msg("user", "问题")], session_id="s")
    assert hm.append_stream_part("s", "content", "开头", "m", "")
    with monkeypatch.context() as patch:
        patch.setattr(store, "append_stream_part", lambda *args: False)
        assert not hm.append_stream_part("s", "content", "结尾", "m", "")
        failed = hm.pending_for_exit(store)
    # 领取待写队列后、写出备份前，另一轮提交已成功。
    assert hm.flush_for_exit()
    assert store.get_full_messages("s")[-1]["content"] == "开头结尾"
    store._backup_pending(failed)
    store.close()
    reopened = SessionStore(str(tmp_path))
    try:
        assert reopened.get_full_messages("s")[-1]["content"] == "开头结尾"
        assert not list((tmp_path / "pending-sessions").glob("*.pending"))
    finally:
        reopened.close()


@pytest.mark.parametrize("reason", [sqlite3.OperationalError, RuntimeError])
def test_unreadable_shutdown_version_is_kept_for_review_without_blocking_others(store, tmp_path, monkeypatch, reason):
    hm = history(store, monkeypatch, tmp_path)
    monkeypatch.setattr(hm, "_retry_later", lambda: None)
    for sid in ("a", "b"):
        assert hm.save_session([_msg("user", sid)], session_id=sid)
    version = store.session_repo.exit_version

    def capture(sid):
        if sid == "a":
            raise reason("暂时读不到会话")
        return version(sid)

    with monkeypatch.context() as patch:
        patch.setattr(store, "append_stream_part", lambda *args: False)
        patch.setattr(store.session_repo, "exit_version", capture)
        for sid in ("a", "b"):
            assert not hm.append_stream_part(sid, "content", "回复", "m", "")
        failed = hm.pending_for_exit(store)
    store._backup_pending(failed)
    store.close()
    reopened = SessionStore(str(tmp_path))
    try:
        assert [row["content"] for row in reopened.get_full_messages("a")] == ["a"]
        assert [row["content"] for row in reopened.get_full_messages("b")] == ["b", "回复"]
        assert len(list((tmp_path / "pending-sessions").glob("*.conflict"))) == 1
    finally:
        reopened.close()


def test_shutdown_second_backup_failure_leaves_first_readable(store, tmp_path, monkeypatch):
    from pathlib import Path

    assert store.save_session(_session("s", [_msg("user", "问题")]))
    parts = [("content", "开头", "m", "")]
    store._backup_pending({"s": (None, parts)})
    directory = tmp_path / "pending-sessions"
    before = {p: p.read_bytes() for p in directory.glob("*.pending")}
    assert len(before) == 1

    def fail_publish(self, target):
        raise OSError("无法发布第二份备份")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", fail_publish)
        store._backup_pending({"s": (None, parts + [("content", "结尾", "m", "")])})
    assert {p: p.read_bytes() for p in directory.glob("*.pending")} == before
    store._recover_pending()
    assert [row["content"] for row in store.get_full_messages("s")] == ["问题", "开头"]


def test_legacy_exit_backups_restore_newest_first_even_if_files_are_listed_out_of_order(store, tmp_path, monkeypatch):
    """老版本重复退出留下多个同基线文件。目录顺序不能决定能恢复多少文字。"""
    import os
    from pathlib import Path

    assert store.save_session(_session("s", [_msg("user", "问题")]))
    directory = tmp_path / "pending-sessions"
    paths = []
    for index, content in enumerate(["开头", "开头结尾"]):
        monkeypatch.setattr(store, "_pending_backups", {}, raising=False)
        store._backup_pending({"s": (None, [("content", content, "m", "")])})
        new = set(directory.glob("*.pending")) - set(paths)
        assert len(new) == 1
        path = new.pop()
        os.utime(path, (100 + index, 100 + index))
        paths.append(path)
    original = Path.glob

    def oldest_first(self, pattern, *args, **kwargs):
        if self == directory and pattern == "*.pending":
            return iter(paths)
        return original(self, pattern, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "glob", oldest_first)
        store._recover_pending()
    assert store.get_full_messages("s")[-1]["content"] == "开头结尾"
    assert not list(directory.glob("*.pending"))
    assert paths[0].with_suffix(".conflict").exists()


def test_store_retains_database_and_repositories_if_close_did_not_commit(store, monkeypatch):
    db = store._db
    repo = store.session_repo
    monkeypatch.setattr(db, "_start_timer", lambda: None)
    conn = db._conn
    conn.execute("BEGIN")
    assert db.execute_sql("INSERT INTO sessions (session_id, messages) VALUES ('closing', '[]')")[0]
    with monkeypatch.context() as broken:
        broken.setattr(db, "_commit_now", lambda: False)
        store.close()
        assert store.is_initialized and store.session_repo is repo and store._db is db
        assert db._pending_commit and conn.in_transaction
    store.close()
    assert not store.is_initialized and not db.is_connected
    with closing(sqlite3.connect(store._db_path)) as observer:
        assert observer.execute("SELECT messages FROM sessions WHERE session_id='closing'").fetchone() == ("[]",)


def test_close_waits_for_shutdown_flush_and_busy_timeout_restore(store, monkeypatch, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from plugins.storage_backend.utils import history_manager

    entered, finish, closing_started, closed = Event(), Event(), Event(), Event()

    def flush():
        entered.set()
        assert finish.wait(5)
        return True

    def close_store():
        closing_started.set()
        store.close()
        closed.set()

    monkeypatch.setattr(history_manager, "flush_history_for_exit", flush)
    with ThreadPoolExecutor(max_workers=2) as pool:
        shutdown = pool.submit(SessionStore.mark_clean_shutdown)
        try:
            assert entered.wait(5)
            cleanup = pool.submit(close_store)
            assert closing_started.wait(5)
            assert not closed.wait(0.1)
        finally:
            finish.set()
        assert shutdown.result(timeout=5)
        cleanup.result(timeout=5)
    assert closed.is_set() and not store.is_initialized
    assert (tmp_path / "clean_shutdown.flag").is_file()
