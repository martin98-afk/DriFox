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
