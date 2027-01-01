"""旧窗口不能用尚未恢复的会话或过期的流式快照截断 SQLite 正文。"""

import pytest

from tests.core.test_message_log import history, store as store
from tests.core.test_runner_message_snapshot import waiting_writer as waiting_writer


def _write(hm, operation, messages, sid="s"):
    if operation == "update_session_by_id":
        return hm.save_from_frontend(operation, (sid, messages), {})
    return hm.save_from_frontend(operation, (), {"messages": messages, "session_id": sid})


def _rows(*text):
    return [{"role": "assistant" if i % 2 else "user", "content": value} for i, value in enumerate(text)]


def _history_rows(hm):
    messages = hm.get_session_messages("s")
    assert messages is not None
    return messages


def _snapshot_rows(hm):
    snapshot = hm.get_session_by_session_id("s", cache_messages=False)
    assert snapshot is not None
    return snapshot["messages"]


def _contents(store):
    return [row["content"] for row in store.get_full_messages("s")]


@pytest.mark.parametrize("operation", ["save_session", "update_session_by_id"])
@pytest.mark.parametrize("mode", ["cache", "released", "unavailable", "restart", "stream"])
def test_short_frontend_save_never_replaces_longer_history(store, monkeypatch, tmp_path, operation, mode):
    hm = history(store, monkeypatch, tmp_path)
    old = _rows("问题")
    expected = ["问题", "已经写入的回答"]
    if mode == "stream":
        assert hm.save_session(old, session_id="s")
        assert hm.append_stream_part("s", "content", expected[-1], "m", "")
    else:
        assert hm.save_session(_rows(*expected), session_id="s")
    if mode in {"released", "unavailable"}:
        assert hm.remove_session("s", release_messages_only=True)
    if mode == "restart":
        hm = history(store, monkeypatch, tmp_path)
    assert _contents(store) == expected
    with monkeypatch.context() as patch:
        if mode == "unavailable":
            patch.setattr(store.session_repo, "get_full_session", lambda sid: None)
        try:
            _write(hm, operation, old)
        except OSError:
            refused = True
        else:
            refused = False
    hm.flush()
    assert _contents(store) == expected
    assert [row["content"] for row in _history_rows(hm)] == expected
    assert refused


@pytest.mark.parametrize("operation", ["save_session", "update_session_by_id"])
def test_equal_length_stale_reply_cannot_erase_stream_suffix(store, monkeypatch, tmp_path, operation):
    hm = history(store, monkeypatch, tmp_path)
    assert hm.save_session(_rows("问题"), session_id="s")
    assert hm.append_stream_part("s", "content", "回复开头", "m", "")
    stale = list(_snapshot_rows(hm))
    assert hm.append_stream_part("s", "content", "，最新的部分", "m", "")
    try:
        _write(hm, operation, stale)
    except OSError:
        refused = True
    else:
        refused = False
    hm.flush()
    assert _contents(store) == ["问题", "回复开头，最新的部分"]
    assert refused


def test_new_session_and_explicit_edits_still_work(store, monkeypatch, tmp_path):
    hm = history(store, monkeypatch, tmp_path)
    assert _write(hm, "save_session", _rows("问题"))
    assert _write(hm, "update_session_by_id", _rows("问题", "回答"))
    assert hm.update_session_by_id("s", _rows("修改后的问题"))
    assert _contents(store) == ["修改后的问题"]
    assert hm.save_cleared_session("s")
    assert _contents(store) == []
    assert _write(hm, "save_session", _rows("新问题"))
    assert _contents(store) == ["新问题"]


@pytest.mark.parametrize("operation", ["save_session", "update_session_by_id"])
@pytest.mark.parametrize("field", ["content", "reasoning_content"])
def test_other_writer_appending_between_check_and_save_does_not_lose_content(
    store, monkeypatch, tmp_path, operation, field
):
    hm = history(store, monkeypatch, tmp_path)
    assert hm.save_session(_rows("问题"), session_id="s")
    assert hm.append_stream_part("s", field, "起始", "m", "")
    stale = list(_snapshot_rows(hm))
    stale[-1] = {k: v for k, v in stale[-1].items() if k != "_partial"}
    saved = store.save_session

    def append_and_save(record):
        assert store.append_stream_part("s", field, "新增", "m", "")
        return saved(record)

    with monkeypatch.context() as patch:
        patch.setattr(store, "save_session", append_and_save)
        with pytest.raises(OSError):
            _write(hm, operation, stale)
    hm.flush()
    assert store.get_full_messages("s")[-1][field] == "起始新增"
    assert _history_rows(hm)[-1][field] == "起始新增"
    # 只有旧窗口请求失效，执行进程中的同一轮仍可继续写入。
    assert hm.append_stream_part("s", field, "收尾", "m", "")
    assert store.get_full_messages("s")[-1][field] == "起始新增收尾"


@pytest.mark.parametrize("operation", ["save_session", "update_session_by_id"])
def test_frontend_checks_normalized_rows_not_just_raw_length(store, monkeypatch, tmp_path, operation):
    hm = history(store, monkeypatch, tmp_path)
    assert hm.save_session(_rows("问题", "答案"), session_id="s")
    with pytest.raises(OSError):
        _write(hm, operation, _rows("问题") + [{"content": "缺正文角色"}])
    assert _contents(store) == ["问题", "答案"]


@pytest.mark.parametrize("operation", ["save_session", "update_session_by_id"])
def test_frontend_finishing_a_partial_reply_keeps_text_and_thoughts(store, monkeypatch, tmp_path, operation):
    hm = history(store, monkeypatch, tmp_path)
    assert hm.save_session(_rows("问题"), session_id="s")
    assert hm.append_stream_part("s", "reasoning_content", "思考", "m", "")
    assert hm.append_stream_part("s", "content", "开头", "m", "")
    complete = _rows("问题", "开头结尾")
    with pytest.raises(OSError):
        _write(hm, operation, complete)
    complete[-1]["reasoning_content"] = "思考经过"
    assert _write(hm, operation, complete)
    assert _contents(store) == ["问题", "开头结尾"]
    assert store.get_full_messages("s")[-1]["reasoning_content"] == "思考经过"


@pytest.mark.parametrize("operation", ["save_session", "update_session_by_id"])
def test_frontend_pending_interjection_does_not_consume_a_live_reply(store, monkeypatch, tmp_path, operation):
    hm = history(store, monkeypatch, tmp_path)
    assert hm.save_session(_rows("问题"), session_id="s")
    question = list(_history_rows(hm))
    assert hm.append_stream_part("s", "content", "第一段", "m", "")
    pending = {"role": "user", "content": "待处理", "_interject_pending": True}
    assert _write(hm, operation, question + [pending])
    assert _contents(store) == ["问题", "待处理", "第一段"]
    assert [row["content"] for row in _history_rows(hm)] == _contents(store)
    assert hm.append_stream_part("s", "content", "第二段", "m", "")
    assert _contents(store) == ["问题", "待处理", "第一段第二段"]


@pytest.mark.parametrize("operation", ["save_session", "update_session_by_id"])
def test_frontend_cannot_shorten_last_completed_answer_with_an_old_prefix(store, monkeypatch, tmp_path, operation):
    hm = history(store, monkeypatch, tmp_path)
    assert hm.save_session(_rows("问题", "回复开头结尾"), session_id="s")
    with pytest.raises(OSError):
        _write(hm, operation, _rows("问题", "回复开头"))
    assert _contents(store) == ["问题", "回复开头结尾"]


@pytest.mark.parametrize("operation", ["save_session", "update_session_by_id"])
@pytest.mark.parametrize("recovered", [False, True])
def test_uncommitted_suffix_survives_old_frontend_reply(store, monkeypatch, tmp_path, operation, recovered):
    hm = history(store, monkeypatch, tmp_path)
    assert hm.save_session(_rows("提问"), session_id="s")
    assert hm.append_stream_part("s", "content", "开头", "m", "")
    stale = list(_snapshot_rows(hm))
    append = store.append_stream_part
    with monkeypatch.context() as patch:
        patch.setattr(store, "append_stream_part", lambda *args: False)
        assert not hm.append_stream_part("s", "content", "暂时未写入", "m", "")
        if recovered:
            patch.setattr(store, "append_stream_part", append)
        with pytest.raises(OSError):
            _write(hm, operation, stale)
    assert hm.flush_for_exit()
    assert _contents(store) == ["提问", "开头暂时未写入"]
    assert _history_rows(hm)[-1]["content"] == "开头暂时未写入"
    assert not hm._failed_parts


@pytest.mark.parametrize("operation", ["save_session", "update_session_by_id"])
@pytest.mark.parametrize("phase", ["copying", "queued"])
def test_frontend_save_cannot_cancel_background_snapshot(store, waiting_writer, operation, phase):
    hm, queue, drain, _ = waiting_writer
    assert hm.save_session(_rows("初始"), session_id="s")
    rejected = []

    def try_stale():
        try:
            _write(hm, operation, _rows("初始"))
        except OSError:
            rejected.append(True)

    class DuringCopy:
        def __deepcopy__(self, memo):
            try_stale()
            return "已复制"

    if phase == "copying":
        queue("s", "最新", extra=DuringCopy())
    else:
        queue("s", "最新")
        try_stale()
    assert _write(hm, "save_session", _rows("其他会话"), sid="second")
    drain()
    assert _contents(store) == ["最新"]
    assert store.get_full_messages("second")[0]["content"] == "其他会话"
    assert rejected == [True]


@pytest.mark.parametrize("restart", [False, True])
def test_interjection_preserves_active_reply_in_history_cache(store, monkeypatch, tmp_path, restart):
    hm = history(store, monkeypatch, tmp_path)
    assert hm.save_session(_rows("问题"), session_id="s")
    question = list(_history_rows(hm))
    assert hm.append_stream_part("s", "content", "回复", "m", "")
    if restart:
        hm = history(store, monkeypatch, tmp_path)
    pending = {"role": "user", "content": "插话", "_interject_pending": True}
    assert hm.save_session(question + [pending], session_id="s")
    assert _contents(store) == ["问题", "插话", "回复"]
    assert [row["content"] for row in _history_rows(hm)] == _contents(store)
    assert hm.append_stream_part("s", "content", "结束", "m", "")
    assert _contents(store) == ["问题", "插话", "回复结束"]
    assert hm.save_session(_rows("问题", "回复结束"), session_id="s")
    assert [row["content"] for row in _history_rows(hm)] == ["问题", "回复结束"]
    assert "s" not in hm._streaming_ids


def test_pending_frontend_snapshot_conflict_is_preserved_once(store, monkeypatch, tmp_path):
    hm = history(store, monkeypatch, tmp_path)
    assert hm.save_session(_rows("问题"), session_id="s")
    assert hm.append_stream_part("s", "content", "旧", "m", "")
    stale = list(_snapshot_rows(hm))
    stale[-1] = {k: v for k, v in stale[-1].items() if k != "_partial"}
    with monkeypatch.context() as patch:
        patch.setattr(store, "save_session", lambda record: False)
        patch.setattr(hm, "_retry_later", lambda: None)
        with pytest.raises(OSError):
            _write(hm, "save_session", stale)
        assert not hm.flush_for_exit()
    assert store.append_stream_part("s", "content", "回复的后半段", "m", "")
    store._backup_pending({"s": (hm._failed_records["s"], [])})
    directory = tmp_path / "pending-sessions"
    assert len(list(directory.glob("*.pending"))) == 1
    store._recover_pending()
    assert _contents(store) == ["问题", "旧回复的后半段"]
    assert not list(directory.glob("*.pending"))
    assert len(list(directory.glob("*.conflict"))) == 1


@pytest.mark.parametrize("operation", ["save_session", "update_session_by_id"])
@pytest.mark.parametrize("status", ["live", "finished"])
def test_periodic_frontend_snapshot_cannot_split_or_downgrade_reply(store, monkeypatch, tmp_path, operation, status):
    hm = history(store, monkeypatch, tmp_path)
    if status == "live":
        assert hm.save_session(_rows("问题"), session_id="s")
        assert hm.append_stream_part("s", "content", "回复", "m", "")
    else:
        assert hm.save_session(_rows("问题", "回复"), session_id="s")
    current = [dict(row) for row in _snapshot_rows(hm)]
    current[-1]["_partial"] = True
    with pytest.raises(OSError):
        _write(hm, operation, current)
    if status == "live":
        assert hm.append_stream_part("s", "content", "后续", "m", "")
        assert _contents(store) == ["问题", "回复后续"]
        assert _history_rows(hm)[-1]["content"] == "回复后续"
    else:
        assert _contents(store) == ["问题", "回复"]
        assert not store.get_full_messages("s")[-1].get("_partial")


@pytest.mark.parametrize("release", ["remove", "prune", "keep"])
@pytest.mark.parametrize("operation", ["update", "clear"])
def test_failed_full_write_is_the_openable_version(store, tmp_path, monkeypatch, release, operation):
    hm = history(store, monkeypatch, tmp_path)
    monkeypatch.setattr(hm, "_retry_later", lambda: None)
    assert hm.save_session(_rows("问题"), session_id="s")
    with monkeypatch.context() as unavailable:
        unavailable.setattr(store, "save_session", lambda record: False)
        if operation == "update":
            with pytest.raises(OSError):
                hm.update_session_by_id("s", _rows("问题", "最新回答"))
            expected = ["问题", "最新回答"]
        else:
            assert not hm.save_cleared_session("s")
            expected = []
        assert _contents(store) == ["问题"]
        if release == "remove":
            hm.remove_session("s", release_messages_only=True)
        if release == "prune":
            hm.release_messages_except(set())
        assert [row["content"] for row in _history_rows(hm)] == expected
        assert [row["content"] for row in _snapshot_rows(hm)] == expected
        assert [row["content"] for row in hm.get_sessions_messages_bulk(["s"])["s"]] == expected
    assert hm.flush_for_exit()
    assert _contents(store) == expected
    assert [row["content"] for row in _history_rows(hm)] == expected


@pytest.mark.parametrize("operation", ["update", "clear", "finish"])
def test_failed_full_write_navigation_matches_search(store, tmp_path, monkeypatch, operation):
    hm = history(store, monkeypatch, tmp_path)
    monkeypatch.setattr(hm, "_retry_later", lambda: None)
    for sid in ("a", "s", "b"):
        assert hm.save_session(_rows("数据库原稿"), session_id=sid)
    if operation == "finish":
        assert hm.append_stream_part("s", "content", "回复开头", "m", "")
    with monkeypatch.context() as unavailable:
        unavailable.setattr(store, "save_session", lambda record: False)
        if operation == "clear":
            assert not hm.save_cleared_session("s")
            expected = []
        else:
            expected = ["替换问题", "回复开头结尾"]
            with pytest.raises(OSError):
                hm.update_session_by_id("s", _rows(*expected))
        hm.release_messages_except(set())
        page = hm.get_session_message_window("s", limit=1)
        assert page["message_count"] == len(expected)
        assert [row["content"] for row in page["messages"]] == expected[-1:]
        old = hm.search_session_content("数据库原稿", session_ids=["a", "s", "b"], limit=2)
        assert [hit["session_id"] for hit in old] == ["a", "b"]
        hits = hm.search_session_content("回复开头结尾", session_ids=["s", "b", "s"])
        if expected:
            assert len(hits) == 1
            hit = hits[0]
            assert hit["message_id"] == page["messages"][0]["message_id"]
            found = hm.get_session_message_window("s", message_around_id=hit["message_id"], limit=1)
            assert found["messages"] == page["messages"]
        else:
            assert not hits
    assert hm.flush_for_exit()
    assert _contents(store) == expected


@pytest.mark.parametrize("release", ["thread", "callback"])
def test_cache_sweep_cannot_clear_a_record_being_committed(store, monkeypatch, tmp_path, release):
    """关窗触发回收时，另一个窗口的写入仍可能持有内存记录。"""
    from concurrent.futures import ThreadPoolExecutor

    hm = history(store, monkeypatch, tmp_path)
    assert hm.save_session(_rows("问题"), session_id="s")
    save = store.save_session
    attempts = []

    def interrupted(record):
        if release == "thread":
            with ThreadPoolExecutor(max_workers=1) as pool:
                attempts.append(pool.submit(hm.release_messages_except, set()).result(timeout=3))
        else:
            attempts.append(hm.release_messages_except(set()))
        return save(record)

    monkeypatch.setattr(store, "save_session", interrupted)
    assert hm.save_session(_rows("问题", "最后的回复"), session_id="s")
    assert _contents(store) == ["问题", "最后的回复"]
    assert attempts == [0]
    assert hm.release_messages_except(set()) == 1
    assert [row["content"] for row in _history_rows(hm)] == _contents(store)


@pytest.mark.parametrize("release_only", [True, False])
def test_cache_drop_inside_store_write_never_clears_the_submitted_record(store, monkeypatch, tmp_path, release_only):
    hm = history(store, monkeypatch, tmp_path)
    save = store.save_session

    def close(record):
        hm.remove_session("s", release_messages_only=release_only)
        return save(record)

    monkeypatch.setattr(store, "save_session", close)
    assert hm.save_session(_rows("完整消息"), session_id="s")
    assert _contents(store) == ["完整消息"]


@pytest.mark.parametrize("finished", [True, False])
def test_sqlite_list_recovery_preserves_a_failed_save(store, monkeypatch, tmp_path, finished):
    hm = history(store, monkeypatch, tmp_path)
    monkeypatch.setattr(hm, "_retry_later", lambda: None)
    with monkeypatch.context() as patch:
        patch.setattr(store, "get_sessions_lightweight", lambda **kwargs: None)
        patch.setattr(store, "save_session", lambda row: False)
        with pytest.raises(OSError):
            hm.save_session(_rows("需要保留的正文"), session_id="s", title="重试")
    read = store.get_sessions_lightweight

    def load_then_retry(**kwargs):
        rows = read(**kwargs)
        if finished:
            hm._retry_failed_writes()
        return rows

    monkeypatch.setattr(store, "get_sessions_lightweight", load_then_retry)
    assert [row["title"] for row in hm.get_history_list(sync_db=False)] == ["重试"]
    assert hm.flush_for_exit()
    assert _contents(store) == ["需要保留的正文"]


@pytest.mark.parametrize("change", ["delete", "rename"])
def test_first_list_read_does_not_consume_a_later_commit(store, monkeypatch, tmp_path, change):
    """另一个连接可在轻量查询返回到内存索引发布之间提交变更。"""
    import sqlite3
    from contextlib import closing
    from pathlib import Path

    assert store.save_session({"session_id": "s", "title": "旧标题", "messages": _rows("内容")})
    hm = history(store, monkeypatch, tmp_path)
    path = Path(store._db._conn.execute("PRAGMA database_list").fetchone()[2])
    assert path.resolve().is_relative_to(tmp_path.resolve())
    load = store.get_sessions_lightweight

    def before_change(**kwargs):
        rows = load(**kwargs)
        with closing(sqlite3.connect(path)) as other, other:
            if change == "delete":
                other.execute("DELETE FROM sessions WHERE session_id='s'")
            else:
                other.execute("UPDATE sessions SET title='已改名', user_edited_title=1 WHERE session_id='s'")
        return rows

    with monkeypatch.context() as patch:
        patch.setattr(store, "get_sessions_lightweight", before_change)
        assert hm._ensure_history_loaded()
    titles = [row["title"] for row in hm.get_history_list(sync_db=True)]
    assert titles == ([] if change == "delete" else ["已改名"])
