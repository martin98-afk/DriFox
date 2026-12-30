"""历史导航与大批量首写的同步边界，走实际 SQLite 存储插件。"""

from threading import Event, get_ident

import pytest

from plugins.storage_backend.store import message_log
from tests.core.test_storage_engine_fast_paths import history as history
from tests.core.test_storage_engine_fast_paths import msg, put


def test_header_and_resave_do_not_read_message_bodies(history, monkeypatch):
    metadata = {"model": {"model_name": "demo"}, "workdir": "D:/workspace"}
    record = {
        "session_id": "older",
        "project": "原项目",
        "worktree_path": "D:/checkout",
        "metadata": metadata,
        "team_run_id": "team",
        "agent_name": "leader",
        "team_members": '["leader"]',
        "pinned": True,
        "last_api_prompt_tokens": 987,
        "last_api_prompt_from_usage": False,
        "messages": [msg("仅存于数据库")],
    }
    engine = history._session_store
    assert engine.save_session(record)
    history._history_loaded = True
    assert history.peek_session_record("older") is None
    monkeypatch.setattr(engine, "get_full_session", lambda *_: pytest.fail("不应加载消息"))
    header = history.get_session_header("older")
    assert header["project"] == "原项目" and header["metadata"] == metadata
    assert header["worktree_path"] == "D:/checkout"
    assert not {"messages", "system_prompt", "compaction_state", "compaction_cache"}.intersection(header)
    assert history.get_session_header("missing") is None
    history.save_session([msg("更新")], session_id="older", project="原项目")
    saved = engine.get_session_header("older")
    for key in ("team_run_id", "agent_name", "team_members", "pinned", "metadata", "last_api_prompt_tokens"):
        assert saved[key] == record[key]
    assert saved["last_api_prompt_from_usage"] == 0
    history.peek_session_record("older")["project"] = "新项目"
    history._streaming_ids.add("older")
    assert history.get_session_header("older")["project"] == "新项目"


def test_header_legacy_storage_can_skip_full_fallback(history, monkeypatch):
    engine = history._session_store
    put(history, "old", [msg("兼容")])
    monkeypatch.delattr(type(engine), "get_session_header")
    assert history.get_session_header("old", allow_full_read=False) is None
    assert history.get_session_header("old")["session_id"] == "old"


def _large_history():
    return [msg("上半段定位"), *[msg(f"{i} " + "正文内容" * 512) for i in range(150)], msg("末尾定位")]


def test_search_remains_current_while_background_index_is_pending(history, monkeypatch):
    store = history._session_store.store
    conn = store._db._conn
    main = get_ident()
    entered, release, finished = Event(), Event(), Event()
    original = message_log.backfill_session
    workers = []

    def delayed(connection, sid, stop):
        workers.append(get_ident())
        entered.set()
        try:
            assert release.wait(5)
            original(connection, sid, stop)
        finally:
            finished.set()

    monkeypatch.setattr(message_log, "backfill_session", delayed)
    messages = _large_history()
    try:
        put(history, "large", messages)
        assert entered.wait(3) and main not in workers
        assert conn.execute("SELECT COUNT(*) FROM session_search_keys").fetchone()[0] == 0
        assert conn.execute("SELECT session_id FROM session_search_pending").fetchone()[0] == "large"
        assert store.get_full_messages("large") == messages
        assert history.search_session_content("上半段定位", session_ids=["large"])[0]["message_index"] == 0
        put(history, "large", messages[1:] + [msg("追加正文")])
        expected = history.search_session_content("末尾定位", session_ids=["large"])
        assert expected[0]["message_index"] == len(messages) - 2
    finally:
        release.set()
        assert finished.wait(5)
    assert not conn.execute("SELECT 1 FROM session_search_pending").fetchone()
    assert history.search_session_content("末尾定位", session_ids=["large"]) == expected
    assert not history.search_session_content("上半段定位", session_ids=["large"])
    assert history.search_session_content("追加正文", session_ids=["large"])[0]["message_index"] == len(messages) - 1


def test_interrupted_index_resumes_without_losing_or_reviving_messages(history, monkeypatch):
    store = history._session_store.store
    conn = store._db._conn
    pending = []
    monkeypatch.setattr(store.session_repo, "_schedule_index", pending.append)
    for sid in ("keep", "remove"):
        put(history, sid, _large_history())
    assert pending == ["keep", "remove"]
    assert store.delete_session("remove")
    stop = Event()
    original = message_log._fts_put

    def interrupt(*args):
        stop.set()
        return original(*args)

    with monkeypatch.context() as patch:
        patch.setattr(message_log, "_fts_put", interrupt)
        message_log.drain_pending_search(conn, stop)
    assert conn.execute("SELECT COUNT(*) FROM session_search_pending").fetchone()[0] == 1
    message_log.drain_pending_search(conn)
    assert not conn.execute("SELECT 1 FROM session_search_pending").fetchone()
    assert conn.execute("SELECT COUNT(*) FROM session_search_keys").fetchone()[0] == len(_large_history())
    assert list(message_log.fts_match(conn, "上半段定位")) == ["keep"]


def test_branch_reuses_only_verified_snapshot_and_preserves_duplicates(history, monkeypatch):
    engine = history._session_store
    original = msg("原始", "assistant", reasoning_content="完整思考", tool_calls=[{"value": True}])
    messages = [original, msg("中间"), original]
    repo = engine.store.session_repo
    prepared = repo.prepare_branch_save(messages)
    with prepared, monkeypatch.context() as patch:
        patch.setattr(message_log, "pack_object", lambda *_: pytest.fail("不应重新压缩"))
        put(history, "branch", messages)
    assert engine.get_full_session("branch")["messages"] == messages
    # 嵌套的 True 和 1 用普通字典比较会误判相同。写入与后续增量保存都须识别。
    before_edit = repo.prepare_branch_save(messages)
    original["tool_calls"][0]["value"] = 1
    with before_edit:
        put(history, "modified", messages)
    put(history, "branch", messages)
    for sid in ("branch", "modified"):
        restored = engine.get_full_session(sid)["messages"]
        assert type(restored[-1]["tool_calls"][0]["value"]) is int
        assert restored[0]["reasoning_content"] == "完整思考"


def test_failed_initial_write_never_publishes_background_work(history, monkeypatch):
    engine = history._session_store
    repo = engine.store.session_repo
    calls = []
    monkeypatch.setattr(repo, "_schedule_index", calls.append)
    messages = _large_history()
    append = message_log.append_change

    def abort(*args, **kwargs):
        append(*args, **kwargs)
        raise OSError("模拟提交失败")

    with repo.prepare_branch_save(messages), monkeypatch.context() as patch:
        patch.setattr(message_log, "append_change", abort)
        assert not engine.save_session({"session_id": "failed", "messages": messages})
    assert not calls and engine.get_session_header("failed") is None
    assert not engine.store._db._conn.execute("SELECT 1 FROM session_search_pending").fetchone()
    assert "failed" not in repo._digest_snapshot
    put(history, "failed", messages)
    assert calls == ["failed"]
