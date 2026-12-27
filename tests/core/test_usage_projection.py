"""经过真实 SQLite 插件验证用量、历史恢复和读失败的区分。"""

from datetime import date

import pytest

from plugins.session_storage.contracts.storage import SessionUsageReadCapability
from plugins.session_storage.store import message_log
from plugins.session_storage.store.serde import serialize
from plugins.session_storage.utils import token_usage_stats as stats
from tests.core.test_storage_engine_fast_paths import history as history, msg, put


def _reply(index):
    return msg(
        f"结果 {index}",
        "assistant",
        timestamp=f"2026-12-0{1 + index % 2} 02:33:44",
        model_name=f"model-{index % 3}",
        token_usage={"input": 200, "output": index, "cache_read": 10, "input_includes_cache": True},
        reasoning_content="长推理" * 2500,
        arguments={"items": [index]},
        diff="+" * 10000,
    )


def test_sqlite_usage_reads_no_extras_and_preserves_duplicates(history, monkeypatch):
    engine = history._session_store
    assert isinstance(history._session_store, SessionUsageReadCapability)
    messages = [msg("内容"), _reply(0), _reply(0), _reply(1), _reply(2), _reply(3)]
    messages[-1]["token_usage"]["estimated"] = True
    put(history, "costs", messages)
    db = engine.store._db
    with db.atomic_write() as conn:
        conn.execute("UPDATE sessions SET updated_at='2026-12-02 12:00:00' WHERE session_id='costs'")
    assert history.append_stream_part("costs", "content", "回复中", "", "")
    expected = stats._contribution(engine.get_full_messages("costs"))
    assert expected["days"] == {"2026-12-01": [600, 2], "2026-12-02": [200, 1]}
    decode = message_log.deserialize

    def track(raw):
        result = decode(raw)
        assert not {"arguments", "reasoning_content", "diff"}.intersection(result)
        return result

    with monkeypatch.context() as scoped:
        scoped.setattr(message_log, "deserialize", track)
        assert stats._read_contribution(db, engine, "costs") == expected
        scoped.setattr(stats, "_get_engine", lambda: engine)
        actual = stats.collect_daily_usage(today=date(2026, 12, 3), days=4)
        assert actual["days"] == expected["days"]
    # 核对统计之后，完整恢复和流式尾部保持原样。
    opened = engine.get_full_messages("costs")
    assert opened[-1]["content"] == "回复中"
    assert opened[1]["reasoning_content"] == messages[1]["reasoning_content"]
    assert opened[-2]["arguments"] == messages[-1]["arguments"]


def test_usage_edits_legacy_and_deleted_session(history, monkeypatch):
    engine = history._session_store
    db = engine.store._db
    replies = [_reply(2), _reply(1)]
    with db.atomic_write() as conn:
        conn.execute("INSERT INTO sessions(session_id,messages) VALUES(?,?)", ("old", serialize(replies)))
    assert stats._read_contribution(db, engine, "old") == stats._contribution(replies)
    put(history, "old", replies[:1])
    assert stats._read_contribution(db, engine, "old") == stats._contribution(replies[:1])
    with monkeypatch.context() as scoped:
        scoped.setattr(engine, "get_usage_messages", lambda sid: None)
        with pytest.raises(RuntimeError, match="暂时无法读取"):
            stats._read_contribution(db, engine, "old")
    assert engine.delete_session("old")
    assert stats._read_contribution(db, engine, "old") == {}


def test_usage_projection_decodes_unique_objects_across_batches(history, monkeypatch):
    engine = history._session_store
    source = [_reply(1), *[msg(f"结果 {i}", "tool") for i in range(425)], _reply(2)]
    messages = [*source, *reversed(source), *source]
    put(history, "batch", messages)
    decoded = []
    decode = message_log.deserialize

    def counted(raw):
        decoded.append(1)
        return decode(raw)

    monkeypatch.setattr(message_log, "deserialize", counted)
    rows = engine.get_usage_messages("batch")
    assert len(decoded) == len(source)
    assert [row["token_usage"]["output"] for row in rows] == [1, 2, 2, 1, 1, 2]
    assert all("content" not in row for row in rows)
    assert stats._contribution(rows) == stats._contribution(messages)


def test_missing_object_does_not_replace_statistics(history, monkeypatch):
    engine = history._session_store
    db = engine.store._db
    put(history, "broken", [_reply(1), _reply(2)])
    monkeypatch.setattr(stats, "_get_db", lambda: db)
    monkeypatch.setattr(stats, "_get_engine", lambda: engine)
    stats.clear_cache()
    try:
        today = date(2026, 12, 3)
        before = stats.load_daily_usage(today)
        assert before["days"] == {"2026-12-01": [200, 2], "2026-12-02": [200, 1]}
        with db.atomic_write() as conn:
            conn.execute(
                "DELETE FROM session_message_objects WHERE session_id=? AND digest=?",
                ("broken", message_log.digest(_reply(1))),
            )
            conn.execute("INSERT OR REPLACE INTO token_usage_dirty VALUES('broken',randomblob(8))")
        after = stats.load_daily_usage(today)
        assert after["stale"] and after["days"] == before["days"]
        assert db.execute_sql("SELECT session_id FROM token_usage_dirty WHERE session_id='broken'")[1]
    finally:
        stats.clear_cache()
