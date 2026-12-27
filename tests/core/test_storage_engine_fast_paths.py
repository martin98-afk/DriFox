"""从实际插件注册入口验证会话读写、迁移和索引，避免绕过包装层。"""

import runpy
import sqlite3
from typing import Any, cast
from pathlib import Path

import pytest

from plugins.session_storage.store import message_log
from plugins.session_storage.store.serde import serialize
from plugins.session_storage.store.session_store import SessionStore
from plugins.session_storage.registries.storage_registry import StorageRegistry
from plugins.session_storage.utils.db_manager import DatabaseManager
from plugins.session_storage.utils.history_manager import HistoryManager


@pytest.fixture
def history(tmp_path, monkeypatch):
    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LLM_SESSION_SQLITE", "1")
    monkeypatch.setattr(SessionStore, "_instance", None)
    monkeypatch.setattr(DatabaseManager, "_instance", None)
    monkeypatch.setattr(SessionStore, "_start_background_maintenance", lambda *a: None)
    monkeypatch.setattr(HistoryManager, "_prewarm_history", lambda *a: None)
    registry = StorageRegistry()
    monkeypatch.setattr(StorageRegistry, "get_instance", staticmethod(lambda: registry))
    plugin = Path(__file__).resolve().parents[2] / "plugins/system-storages/storages/sqlite.py"
    runpy.run_path(str(plugin))["register"](registry)
    manager = HistoryManager()
    assert manager._session_store is registry.get_active()
    try:
        yield manager
    finally:
        cast(Any, registry.get_active()).store.close()


def put(history, sid, msgs):
    assert history._session_store.save_session({"session_id": sid, "messages": msgs, "message_count": len(msgs)})


def msg(text, role="user", **fields):
    return {"role": role, "content": text, **fields}


def test_window_and_full_read_decode_once(history, monkeypatch):
    put(history, "big", [msg(str(i)) for i in range(3000)])
    history.get_history_list()
    calls = []
    decode = message_log.deserialize
    monkeypatch.setattr(message_log, "deserialize", lambda raw: calls.append(1) or decode(raw))
    page = history.get_session_message_window("big", limit=60)
    assert len(calls) == 60
    assert page["start_index"] == 2940
    assert page["next_before_index"] == 2940
    target = page["messages"][7]["message_id"]
    sql = []
    conn = history._session_store.store._db._conn
    conn.set_trace_callback(sql.append)
    try:
        around = history.get_session_message_window("big", message_around_id=target, limit=5)
        assert around["messages"][2]["message_id"] == target
        assert sum("FROM session_message_events" in q for q in sql) == 1
        sql.clear()
        assert len(history.get_session_by_session_id("big", cache_messages=False)["messages"]) == 3000
        assert sum("FROM session_message_events" in q for q in sql) == 1
        assert len(calls) == 3065
    finally:
        conn.set_trace_callback(None)


def test_index_uses_current_occurrence_and_scope_without_scanning(history, monkeypatch):
    repeated = msg("工具文本 Straße", "tool", arguments={"x": 1})
    put(history, "a", [repeated, msg("已删除文本"), repeated])
    put(history, "a", [repeated, msg("新的正文"), repeated, msg("尾部")])
    put(history, "b", [msg([{"type": "text", "text": "工具文本"}])])
    put(history, "c", [msg("工具文本")])
    target = history.get_session_message_window("a")["messages"][2]["message_id"]
    monkeypatch.setattr(history, "get_session_message_window", lambda *a, **kw: pytest.fail("不应分页扫描"))
    assert history.search_session_content("已删除文本", session_ids=["a"]) == []
    hits = history.search_session_content("工具文本", session_ids=["b", "a", "a"])
    assert [hit["session_id"] for hit in hits] == ["b", "a"]
    assert hits[1]["message_id"] == target
    assert history.search_session_content("STRASSE", session_ids=["a"])[0]["message_index"] == 2
    assert history.search_session_content("工具文本", session_ids=["c", "a"], limit=1)[0]["session_id"] == "c"
    monkeypatch.setattr(message_log, "packed_refs", lambda *a: pytest.fail("无命中不应重放会话"))
    assert history.search_session_content("从未出现", session_ids=["a", "b"]) == []


def test_undo_dedup_delete_and_false_positive(history):
    conn = history._session_store.store._db._conn
    for _ in range(5):
        put(history, "one", [msg("abcdef")])
        put(history, "one", [msg("abc bcd cde def")])
    assert conn.execute("SELECT COUNT(*) FROM session_search_keys").fetchone()[0] == 2
    assert conn.execute(f"SELECT COUNT(*) FROM {message_log.FTS_TABLE}").fetchone()[0] == 2
    assert history.search_session_content("abcdef", session_ids=["one"]) == []
    assert history._session_store.delete_session("one")
    assert conn.execute("SELECT COUNT(*) FROM session_search_keys").fetchone()[0] == 0
    assert conn.execute(f"SELECT COUNT(*) FROM {message_log.FTS_TABLE}").fetchone()[0] == 0


def test_stream_change_preserves_cache_but_external_write_reloads(history, monkeypatch):
    engine = history._session_store
    put(history, "s", [msg("提问内容")])
    history.get_history_list()
    original = engine.get_sessions_lightweight
    calls = []
    monkeypatch.setattr(engine, "get_sessions_lightweight", lambda **kw: calls.append(1) or original(**kw))
    for part in ("未完成", "的回复"):
        assert history.append_stream_part("s", "content", part, "", "")
        assert history.get_history_list()
    assert not calls
    hit = history.search_session_content("未完成的回复", session_ids=["s"])[0]
    assert hit["message_index"] == 1 and hit["role"] == "assistant"
    assert engine.update_session_title("s", "当前连接修改")
    assert history.get_history_list()[0]["title"] == "当前连接修改"
    with sqlite3.connect(engine._db_path) as other:
        other.execute("UPDATE sessions SET title='其他连接修改' WHERE session_id='s'")
    other.close()
    assert history.get_history_list()[0]["title"] == "其他连接修改"
    assert len(calls) == 2


def test_upgrade_search_before_and_after_pending_backfill(history):
    engine = history._session_store
    conn = engine.store._db._conn
    put(history, "s", [msg(f"历史内容{i}") for i in range(301)])
    with conn:
        conn.execute("INSERT INTO sessions(session_id,messages) VALUES(?,?)", ("legacy", serialize([msg("历史内容")])))
        conn.execute(f"DROP TABLE {message_log.FTS_TABLE}")
        conn.execute("CREATE VIRTUAL TABLE session_message_fts USING fts5(content)")
    message_log.initialize_message_log(engine.store._db)
    for pending in (2, 0):
        assert conn.execute("SELECT COUNT(*) FROM session_search_pending").fetchone()[0] == pending
        hits = engine.search_session_content("历史内容", session_ids=["legacy", "s"], limit=2)
        assert [hit["message_index"] for hit in hits] == [0, 300]
        message_log.drain_pending_search(conn)
    assert conn.execute("SELECT COUNT(*) FROM session_search_keys").fetchone()[0] == 302


def test_broad_match_keeps_late_hits_and_newest_only(history, monkeypatch):
    put(history, "bulk", [msg(f"公共内容{i}") for i in range(520)])
    put(history, "later", [msg("公共内容"), *[msg("没有命中")] * 10])
    ids = ["later", "bulk"]
    hits = history.search_session_content("公共内容", session_ids=ids)
    assert [hit["message_index"] for hit in hits] == [0, 519]
    monkeypatch.setattr(history._session_store, "search_session_content", lambda *a, **kw: None)
    assert history.search_session_content("公共内容", session_ids=ids, page_size=4) == hits
    assert history.search_session_content("公共内容", session_ids=ids, is_cancelled=lambda: True) == []
