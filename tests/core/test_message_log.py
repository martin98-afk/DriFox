"""真实 SQLite 消息日志的跨连接恢复、原子提交和历史操作。"""

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from plugins.storage_backend.store import message_log
from plugins.storage_backend.store.serde import serialize
from plugins.storage_backend.store.session_store import SessionStore
from plugins.storage_backend.utils.db_manager import DatabaseManager
from plugins.storage_backend.utils.history_manager import HistoryManager


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(SessionStore, "_instance", None)
    monkeypatch.setattr(DatabaseManager, "_instance", None)
    monkeypatch.setattr(SessionStore, "_start_background_maintenance", lambda *args: None)
    instance = SessionStore(str(tmp_path))
    assert instance.is_initialized
    yield instance
    instance.close()


def history(store, monkeypatch, tmp_path):
    from plugins.storage_backend.utils import history_manager

    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    monkeypatch.setenv("LLM_SESSION_SQLITE", "0")
    hm = HistoryManager()
    hm._session_store = store
    hm._use_sqlite = True
    return hm


@pytest.mark.parametrize("loaded", [False, True])
def test_leaving_team_discards_only_blank_member_and_refreshes_group(store, monkeypatch, tmp_path, qtbot, loaded):
    import json

    from plugins.session_backend.core.conversation.chat_session import ChatSession
    from plugins.session_backend.services import team_history
    from plugins.session_storage.connection import _watch_history

    hm = history(store, monkeypatch, tmp_path)
    roster = json.dumps([{"window_id": sid, "agent_name": role} for sid, role in (
        ("blank", "plan"), ("letter", "build"), ("stay", "leader"),
    )])
    hook = {"role": "user", "_hook_event": "SessionStart", "content": "启动上下文"}
    mail = {"role": "user", "_hook_event": "TeamMail", "_hook_injected": True,
            "_delivery_id": "team-mail:1", "content": "请处理"}
    for sid, role, messages in (("blank", "plan", [hook]), ("letter", "build", [mail]), ("stay", "leader", [])):
        assert hm.save_session(messages, session_id=sid, title=role, project="项目", team_run_id="run",
                               agent_name=role, team_members=roster, allow_empty=True)
    assert hm.flush_for_exit()
    patches = []
    _, _, initial = _watch_history(hm, lambda version, patch: patches.append(patch))
    assert initial[2][0]["member_count"] == 3

    blank = None
    if loaded:
        blank = ChatSession()
        blank.session_id = "blank"
        blank.metadata["team"] = {"run_id": "run", "agent": "plan"}
        blank.set_messages([hook])
    team_history.clear_member(hm, "blank", blank, "项目")
    stale_letter = None
    if loaded:
        stale_letter = ChatSession()
        stale_letter.session_id = "letter"
        stale_letter.set_messages([hook])
    team_history.clear_member(hm, "letter", stale_letter, "项目")
    assert hm.flush_for_exit()
    assert store.session_repo.get("blank") is None
    saved_mail, = store.session_repo.get("letter", full=True)["messages"]
    assert {key: saved_mail[key] for key in mail} == mail
    persisted_groups = [row for row in history(store, monkeypatch, tmp_path).get_history_list(merge_team=True)
                        if row.get("team_merged")]
    assert [[m["agent_name"] for m in row["members"]] for row in persisted_groups] == [["leader"]]
    qtbot.waitUntil(lambda: bool(patches))
    rows = initial[2][:]
    for start, stop, changed, _ in patches:
        rows[start:stop] = changed
    assert [row["member_count"] for row in rows if row.get("team_merged")] == [1]


def test_edit_delete_undo_truncate_and_duplicate_positions(store):
    repo = store.session_repo
    conn = store._db._conn
    original = [{"role": "user", "content": str(i), "_turn_id": str(i)} for i in range(10)]
    original[1]["arguments"] = {"key": "第一个"}
    original[2]["arguments"] = {"key": "第二个"}
    original.append(dict(original[-1]))
    record = {"session_id": "s", "messages": original}
    assert repo.save(record)
    before = conn.execute("SELECT digest, body FROM session_message_objects").fetchall()
    assert len(before) == 10
    assert repo.save(record)
    assert conn.execute("SELECT count(*) FROM session_message_events").fetchone()[0] == 1

    edited = [dict(m) for m in original]
    edited[4]["content"] = "中部编辑"
    record["messages"] = edited
    assert repo.save(record)
    assert repo.get("s")["messages"][4]["content"] == "中部编辑"
    assert tuple(
        conn.execute("SELECT position, removed, length(refs) FROM session_message_events WHERE revision=2").fetchone()
    ) == (4, 1, 32)
    light = repo.get("s")["messages"]
    removed = light.pop(1)
    record["messages"] = light
    assert repo.save(record)
    assert repo.get_full_messages("s")[1]["arguments"] == {"key": "第二个"}
    assert repo.get("s")["messages"][1]["_x_idx"] == 1
    light.insert(1, removed)
    assert repo.save(record)
    assert repo.get_full_messages("s")[1]["arguments"] == {"key": "第一个"}
    assert repo.get_full_messages("s")[2]["arguments"] == {"key": "第二个"}
    for target in [edited, edited[:4], [], original]:
        assert repo.save({"session_id": "s", "messages": target})
        assert [m["_turn_id"] for m in repo.get_full_messages("s")] == [m["_turn_id"] for m in target]
    assert set(before) <= set(conn.execute("SELECT digest, body FROM session_message_objects"))
    assert conn.execute("SELECT count(*) FROM session_message_objects").fetchone()[0] == 11
    assert repo.get_by_ids(["s"])["s"]["messages"][-1]["content"] == "9"
    assert repo.get_by_project("默认项目")[0]["messages"][4]["content"] == "4"


def test_equal_long_bodies_are_shared_across_read_batches_without_sharing_mutations(store):
    repo = store.session_repo
    sid = "shared-bodies"
    texts = ["文件内容🦊" * 250 + tail for tail in "ABC"]
    messages = [
        {"role": "tool", "content": texts[i % 3], "tool_call_id": str(i), "arguments": {"values": [i]}}
        for i in range(830)
    ]
    messages[0] = messages[-1].copy()
    for edit in (False, True):
        if edit:
            messages[405]["content"] = "中途修改"
        assert repo.save({"session_id": sid, "messages": messages})
        for rows in (repo.get(sid)["messages"], repo.get_full_messages(sid)):
            assert [r["content"] for r in rows] == [m["content"] for m in messages]
            assert [r["tool_call_id"] for r in rows] == [m["tool_call_id"] for m in messages]
            assert len({id(r["content"]) for r in rows}) == 3 + edit
            assert rows[0] is not rows[-1]
            rows[0]["content"] = "仅编辑此处"
            assert rows[-1]["content"] == texts[829 % 3]
            if "arguments" in rows[0]:
                rows[0]["arguments"]["values"].clear()
                assert rows[-1]["arguments"]["values"] == [829]
            else:
                assert rows[0]["_x_idx"] == 0
                assert rows[-1]["arguments"]["values"] == [829]

    window = repo.get_message_window(sid, before_index=829, limit=802)["messages"]
    assert len({id(m["content"]) for m in window}) == 4
    assert [m["message_index"] for m in window] == list(range(27, 829))


def test_history_extras_follow_edited_positions_without_full_replay(store, monkeypatch):
    repo = store.session_repo
    sid = "sparse-extras"
    item = {"role": "assistant", "content": "答复", "arguments": {"files": ["a"]}}
    messages = [item] * 810
    assert repo.save({"session_id": sid, "messages": messages})
    messages[400:402] = [{"role": "user", "content": "插入"}, {**item, "diff": "补丁"}, item]
    assert repo.save({"session_id": sid, "messages": messages})
    messages.append({"role": "user", "content": "追加"})
    assert repo.save({"session_id": sid, "messages": messages})
    monkeypatch.setattr(message_log, "replay", lambda *_: pytest.fail("不应拆分全部历史摘要"))
    selected = repo.load_extras_for_session(sid, [401, 0, 400, 402, 0, -1, 809, 812])
    assert list(selected) == [401, 0, 402]
    assert selected[401]["diff"] == "补丁"
    selected[0]["arguments"]["files"].append("b")
    assert selected[402]["arguments"]["files"] == ["a"]
    assert repo.load_extras_for_session(sid, [809, 810, 811]) == {}
    # 兼容空索引表示全部历史，保活窗内与未剥离的消息除外。
    all_extras = repo.load_extras_for_session(sid, [])
    assert list(all_extras) == [i for i in range(809) if i != 400]
    assert all_extras[401]["diff"] == "补丁"


def test_message_window_reads_only_requested_log_bodies(store, monkeypatch):
    repo = store.session_repo
    messages = [{"role": "user", "content": f"message-{index}"} for index in range(20)]
    assert repo.save({"session_id": "windowed", "messages": messages})

    decoded = []
    original_deserialize = __import__("plugins.storage_backend.store.message_log", fromlist=["deserialize"]).deserialize

    def recording_deserialize(raw):
        decoded.append(raw)
        return original_deserialize(raw)

    monkeypatch.setattr(message_log, "deserialize", recording_deserialize)
    result = repo.get_message_window("windowed", before_index=20, limit=4)

    assert [message["content"] for message in result["messages"]] == [f"message-{i}" for i in range(16, 20)]
    assert [message["message_index"] for message in result["messages"]] == list(range(16, 20))
    assert result["has_more_before"] is True
    assert result["next_before_index"] == 16
    assert len(decoded) == 4


def test_history_manager_exposes_content_capped_window(store, monkeypatch, tmp_path):
    hm = history(store, monkeypatch, tmp_path)
    assert store.session_repo.save(
        {"session_id": "window-api", "messages": [{"role": "user", "content": "x" * 40} for _ in range(3)]}
    )

    result = hm.get_session_message_window("window-api", limit=2, content_limit=8)

    assert [item["message_index"] for item in result["messages"]] == [1, 2]
    assert all(len(item["content"]) == 8 and item["content_truncated"] for item in result["messages"])
    assert result["has_more_before"]
    assert result["compaction_cache"] == {}


def test_window_ids_distinguish_duplicate_message_occurrences(store):
    message = {"role": "user", "content": "repeat"}
    assert store.session_repo.save({"session_id": "window-dupes", "messages": [message, message.copy()]})

    result = store.get_message_window("window-dupes", limit=2)

    assert result["messages"][0]["message_id"] != result["messages"][1]["message_id"]


def test_message_window_can_center_on_stable_message_id(store, monkeypatch, tmp_path):
    hm = history(store, monkeypatch, tmp_path)
    messages = [{"role": "user", "content": f"message-{index}"} for index in range(20)]
    assert store.session_repo.save({"session_id": "around", "messages": messages})
    target_id = store.session_repo.get_message_window("around", before_index=11, limit=1)["messages"][0]["message_id"]

    result = hm.get_session_message_window("around", limit=4, message_around_id=target_id)

    assert result["found"] is True
    assert [message["message_index"] for message in result["messages"]] == [9, 10, 11, 12]
    assert result["messages"][1]["message_id"] == target_id


def test_message_window_rejects_unknown_around_id(store, monkeypatch, tmp_path):
    hm = history(store, monkeypatch, tmp_path)
    assert store.session_repo.save({"session_id": "around-missing", "messages": [{"role": "user", "content": "x"}]})

    result = hm.get_session_message_window("around-missing", limit=4, message_around_id="0:deadbeef")

    assert result["found"] is False
    assert result["messages"] == []


def test_legacy_message_window_returns_stable_ids_for_followup_navigation(store, monkeypatch, tmp_path):
    hm = history(store, monkeypatch, tmp_path)
    messages = [{"role": "user", "content": f"legacy-{index}"} for index in range(6)]
    assert store.session_repo.save({"session_id": "legacy-around", "messages": messages})
    with store._db.atomic_write() as conn:
        conn.execute("UPDATE sessions SET messages=? WHERE session_id=?", (serialize(messages), "legacy-around"))

    first = hm.get_session_message_window("legacy-around", limit=2)
    target_id = first["messages"][0]["message_id"]
    centered = hm.get_session_message_window("legacy-around", limit=3, message_around_id=target_id)

    assert centered["found"] is True
    assert centered["messages"][1]["message_id"] == target_id


def test_history_content_search_finds_older_message_and_returns_locator(store, monkeypatch, tmp_path):
    hm = history(store, monkeypatch, tmp_path)
    messages = [
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "这里记录了独特搜索词 blue-otter-739"},
        {"role": "user", "content": "last"},
    ]
    assert store.session_repo.save({"session_id": "searchable", "messages": messages})

    results = hm.search_session_content("blue-otter-739", session_ids=["searchable"])

    assert len(results) == 1
    assert results[0]["session_id"] == "searchable"
    assert results[0]["message_index"] == 1
    assert results[0]["message_id"] == store.session_repo.get_message_window("searchable", before_index=2, limit=1)[
        "messages"
    ][0]["message_id"]


def test_history_content_search_walks_older_bounded_pages(store, monkeypatch, tmp_path):
    hm = history(store, monkeypatch, tmp_path)
    messages = [{"role": "user", "content": f"row-{index}"} for index in range(250)]
    messages[7] = {"role": "assistant", "content": "the archived needle cobalt-comet-842"}
    assert store.session_repo.save({"session_id": "search-pages", "messages": messages})

    results = hm.search_session_content("cobalt-comet-842", session_ids=["search-pages"], page_size=40)

    assert len(results) == 1
    assert results[0]["message_index"] == 7
    assert "cobalt-comet-842" in results[0]["snippet"]


def test_history_content_search_ignores_queries_shorter_than_three_characters(store, monkeypatch, tmp_path):
    hm = history(store, monkeypatch, tmp_path)
    assert store.session_repo.save({"session_id": "short-query", "messages": [{"role": "user", "content": "ab"}]})

    assert hm.search_session_content("ab", session_ids=["short-query"]) == []


def test_history_content_search_stops_when_cancelled(store, monkeypatch, tmp_path):
    hm = history(store, monkeypatch, tmp_path)
    assert store.session_repo.save({"session_id": "cancel-search", "messages": [{"role": "user", "content": "x"}]})

    results = hm.search_session_content("cancellation", session_ids=["cancel-search"], is_cancelled=lambda: True)

    assert results == []


def test_busy_hook_display_marker_survives_message_log_reload(store):
    from plugins.session_backend.core.conversation.message_content import group_messages_for_display

    messages = [
        {"role": "user", "content": "问题", "_turn_id": "turn-1"},
        {
            "role": "user",
            "content": "子代理已完成",
            "_turn_id": "event-1",
            "_hook_event": "SubAgentFinished",
            "_hook_injected": True,
        },
        {"role": "assistant", "content": "答复"},
    ]
    assert store.save_session({"session_id": "busy-hook", "messages": messages})

    restored = store.get_full_messages("busy-hook")

    assert restored[1]["_hook_injected"] is True
    assert all(not msg.get("_hook_injected") for batch in group_messages_for_display(restored) for msg in batch)


def test_atomic_legacy_migration_rollback_then_retry(store):
    conn = store._db._conn
    original = [{"role": "user", "content": "旧记录"}]
    blob = serialize(original)
    conn.execute("INSERT INTO sessions(session_id, messages) VALUES(?,?)", ("legacy", blob))
    conn.commit()
    assert store.get_session("legacy")["messages"] == original
    conn.execute("""CREATE TEMP TRIGGER abort_write BEFORE UPDATE ON sessions
                    BEGIN SELECT RAISE(ABORT,'模拟磁盘故障'); END""")
    changed = {"session_id": "legacy", "messages": original + [{"role": "assistant", "content": "答复"}]}
    assert not store.save_session(changed)
    assert conn.execute("SELECT messages FROM sessions").fetchone()[0] == blob
    assert conn.execute("SELECT count(*) FROM session_message_events").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM session_message_objects").fetchone()[0] == 0
    conn.execute("DROP TRIGGER abort_write")
    assert store.save_session(changed)
    assert message_log.read_messages(conn, "legacy", 1, 3) == original
    assert store.get_full_messages("legacy") == changed["messages"]


def test_process_exit_without_close_or_flush(tmp_path):
    # 跳过 Python 清理、Qt 关窗和定时器，另一进程直接从 WAL 恢复。
    code = """
import os, sys
from plugins.storage_backend.store.session_store import SessionStore
store = SessionStore(sys.argv[1])
assert store.save_session({"session_id":"s","messages":[{"role":"user","content":"q"}]})
assert store.append_stream_part("s","reasoning_content","think","m","c")
assert store.append_stream_part("s","content","one","m","c")
assert store.append_stream_part("s","content","two","m","c")
os._exit(0)
"""
    assert os.environ["QT_QPA_PLATFORM"] == "offscreen"
    subprocess.run([sys.executable, "-c", code, str(tmp_path)], check=True, cwd=Path(__file__).parents[2], timeout=20)
    conn = sqlite3.connect(tmp_path / "sessions.db")
    try:
        head = message_log.revision(conn.execute("SELECT messages FROM sessions").fetchone()[0])
        got = message_log.read_messages(conn, "s", head, 3)
        assert got[0]["content"] == "q"
        assert got[1]["_partial"] and got[1]["content"] == "onetwo"
        assert got[1]["reasoning_content"] == "think"
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        conn.close()


@pytest.mark.parametrize("legacy,limited", [(False, False), (True, False), (False, True)])
def test_partial_replay_keeps_first_metadata_and_exact_channel_order(store, legacy, limited):
    conn = store._db._conn
    conn.execute("PRAGMA reverse_unordered_selects=ON")
    conn.execute("INSERT INTO session_message_events VALUES ('s',1,0,0,X'')")
    insert = (
        "INSERT INTO session_stream_parts(session_id,revision,field,piece,stamp,model,config) VALUES(?,?,?,?,?,?,?)"
    )
    conn.execute(insert, ("s", 2, "content", "另一版本", "x", None, None))
    conn.execute(insert, ("t", 1, "content", "另一会话", "x", None, None))
    conn.execute(insert, ("s", 1, "reasoning_content", "首", "2026-01-02 12:34:56.123", "first", "a"))
    expected = {
        "_partial": True,
        "role": "assistant",
        "content": "",
        "reasoning_content": "首",
        "timestamp": "2026-01-02 12:34:56",
        "model_name": "first",
        "config_id": "a",
    }
    assert message_log.read_messages(conn, "s", 1, 3) == [expected]
    for i in range(600):
        channel = "reasoning_content" if i % 3 == 0 else "content"
        if legacy and i % 5 == 0:
            channel = "extra"
        part = f"片段{i}\x00"
        conn.execute(insert, ("s", 1, channel, part, "later", "second", "b"))
        expected[channel] = expected.get(channel, "") + part
    original = conn.getlimit(sqlite3.SQLITE_LIMIT_LENGTH)
    if limited:
        conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 1024)
    try:
        assert message_log.read_messages(conn, "s", 1, 3) == [expected]
        page = message_log.read_message_window(conn, "s", 1, None, 2, 3)
        assert page["messages"] == [{**expected, "message_index": 0}]
    finally:
        conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, original)


def test_immediate_updates_and_no_writes_on_flush(store, monkeypatch, tmp_path):
    hm = history(store, monkeypatch, tmp_path)
    messages = [{"role": "user", "content": str(i)} for i in range(16)]
    hm.save_session(messages, session_id="s")
    messages[3]["content"] = "新内容"
    assert hm.update_session_by_id("s", messages)
    assert hm.append_stream_part("s", "content", "片段", "", "")
    assert not hm.peek_session_record("s")["messages"]
    assert hm.get_session_by_session_id("s")["messages"][-1]["content"] == "片段"
    independent = sqlite3.connect(store._db_path)
    try:
        head = message_log.revision(independent.execute("SELECT messages FROM sessions").fetchone()[0])
        got = message_log.read_messages(independent, "s", head, 3)
        assert got[3]["content"] == "新内容" and got[-1]["content"] == "片段"
    finally:
        independent.close()
    assert hm._pending_save_session_id is None and hm._save_timer is None
    changes = store._db._conn.total_changes
    hm.flush()
    assert store._db._conn.total_changes == changes
    assert store._db._conn.execute("PRAGMA synchronous").fetchone()[0] == 2


def test_retry_isolated_by_session_and_delete_cancels_retry(store, monkeypatch, tmp_path):
    hm = history(store, monkeypatch, tmp_path)
    monkeypatch.setattr(hm, "_retry_later", lambda: None)
    real = store.save_session
    monkeypatch.setattr(store, "save_session", lambda r: r["session_id"] == "b" and real(r))
    with pytest.raises(OSError):
        hm.save_session([{"role": "user", "content": "a"}], session_id="a")
    hm.save_session([{"role": "user", "content": "b"}], session_id="b")
    assert store.get_session("b")["messages"][0]["content"] == "b"
    assert not hm.append_stream_part("a", "content", "1", "", "")
    assert not hm.append_stream_part("a", "content", "2", "", "")
    monkeypatch.setattr(store, "save_session", real)
    hm._retry_failed_writes()
    assert store.get_full_messages("a")[-1]["content"] == "12"
    assert hm.delete_history_by_id("a")
    hm._retry_failed_writes()
    for table in ("session_message_events", "session_message_objects", "session_stream_parts"):
        assert store._db._conn.execute(f"SELECT count(*) FROM {table} WHERE session_id='a'").fetchone()[0] == 0
    assert store.get_session("b")


def test_ui_updates_commit_before_close_and_do_not_duplicate_partial(store, monkeypatch, tmp_path):
    from plugins.session_backend.core.conversation.chat_session import ChatSession, SessionManager
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    window = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    window.session_manager = SessionManager()
    session = ChatSession()
    window.session_manager.sessions.append(session)
    window.session_manager.current_index = 0
    window.history_manager = history(store, monkeypatch, tmp_path)
    window._current_session_id = session.session_id
    window._current_project = "demo"
    window._window_id = "test"
    window._team_run_id = ""
    window._is_destroyed = False
    window._session_switched = False
    window._is_streaming = True
    window._round_model_snapshot = lambda: ("model", "config")
    window._get_current_worktree_path = lambda: ""
    window._resolve_session_project_fallback = lambda *a, **kw: "demo"
    window._update_node_preview = lambda: None
    window._notify_history_data_changed = lambda: None
    session.add_user_message("提问")
    window._on_user_added(session)
    assert store.get_full_messages(session.session_id)[0]["content"] == "提问"
    window._persist_stream_piece("reasoning_content", "思考")
    window._persist_stream_piece("content", "回")
    window._persist_stream_piece("content", "答")
    assert store.get_full_messages(session.session_id)[1]["content"] == "回答"
    session.add_assistant_message("回答")
    window._commit_message_change()
    got = store.get_full_messages(session.session_id)
    assert len(got) == 2 and "_partial" not in got[-1]
    changes = store._db._conn.total_changes
    window._session_switched = True
    window._persist_stream_piece("content", "过期")
    session.is_temp = True
    window._session_switched = False
    window._persist_stream_piece("content", "临时")
    assert store._db._conn.total_changes == changes


def test_no_changes_do_not_rewrite_session_or_metadata(store):
    record = {
        "session_id": "same", "messages": [{"role": "user", "content": "问题"}],
        "title": "标题", "pinned": True, "project": "项目",
    }
    repo = store.session_repo
    assert repo.save(record)
    conn = store._db._conn
    before = conn.total_changes
    old = conn.execute("SELECT messages, updated_at FROM sessions").fetchone()
    assert repo.save(record)
    assert repo.update_title("same", "标题")
    assert repo.update_project("same", "项目")
    assert repo.update_pinned("same", True)
    assert conn.total_changes == before
    assert conn.execute("SELECT messages, updated_at FROM sessions").fetchone() == old
    assert repo.update_title("same", "新标题")
    assert conn.total_changes == before + 1
    assert conn.execute("SELECT messages FROM sessions").fetchone()[0] == old[0]


def test_pending_interjection_and_withdraw_keep_stream_prefix(store):
    repo = store.session_repo
    question = {"role": "user", "content": "123"}
    pending = {"role": "user", "content": "2312", "_turn_id": "t", "_interject_pending": True}
    record = {"session_id": "live", "messages": [question]}
    assert repo.save(record)
    assert store.append_stream_part("live", "content", "回复开头", "", "")
    assert repo.save(dict(record, messages=[question, pending]))
    saved = repo.get("live")["messages"]
    assert saved[-2]["_interject_pending"] and saved[-1]["content"] == "回复开头"
    assert store.append_stream_part("live", "content", "后续", "", "")
    assert repo.save(record)
    assert repo.get("live")["messages"][-1]["content"] == "回复开头后续"
    answer = {"role": "assistant", "content": "回复开头后续"}
    assert repo.save(dict(record, messages=[question, answer]))
    assert len(repo.get("live")["messages"]) == 2


@pytest.mark.parametrize("op", ["save", "update"])
def test_pending_interjection_preserves_queued_stream_fragments(store, monkeypatch, tmp_path, op):
    hm = history(store, monkeypatch, tmp_path)
    sid = "failed-fragment"
    question = {"role": "user", "content": "问题", "timestamp": "2026-01-01 00:00:00", "_turn_id": "q"}
    pending = {
        "role": "user",
        "content": "插话",
        "timestamp": "2026-01-01 00:00:01",
        "_turn_id": "i",
        "_interject_pending": True,
    }
    assert hm.save_session([question], session_id=sid)

    def submit(messages):
        if op == "save":
            return hm.save_session(messages, session_id=sid)
        return hm.update_session_by_id(sid, messages)

    append = store.append_stream_part
    assert hm.append_stream_part(sid, "content", "开头", "", "")
    monkeypatch.setattr(store, "append_stream_part", lambda *args: False)
    assert not hm.append_stream_part(sid, "content", "中间", "", "")
    assert not hm.append_stream_part(sid, "content", "后续", "", "")
    # 插话正文已经提交，但旧片段仍失败；必须保留待重试项，不得报告成功或丢失片段。
    with pytest.raises(OSError):
        submit([question, pending])
    assert len(hm._failed_parts[sid]) == 2
    monkeypatch.setattr(store, "append_stream_part", append)
    assert submit([question, pending])
    assert store.get_full_messages(sid)[-1]["content"] == "开头中间后续"
    assert not hm._failed_parts

    # 撤回未消费插话时同样保留未提交片段；重新打开 SQLite 后完整顺序仍然存在。
    monkeypatch.setattr(store, "append_stream_part", lambda *args: False)
    assert not hm.append_stream_part(sid, "content", "撤回时", "", "")
    monkeypatch.setattr(store, "append_stream_part", append)
    assert submit([question])
    # 独立读连接模拟恢复读取，不能依赖 HistoryManager 的内存缓存。
    reader = sqlite3.connect(store._db_path)
    try:
        raw = reader.execute("SELECT messages FROM sessions WHERE session_id=?", (sid,)).fetchone()[0]
        recovered = message_log.read_messages(reader, sid, message_log.revision(raw), 0, full=True)
        assert recovered[-1]["content"] == "开头中间后续撤回时" and recovered[-1]["_partial"] is True
    finally:
        reader.close()
    assert not hm._failed_parts

    # 完整回复到达后必须淘汰旧片段的重试，否则会把最终内容追加两遍。
    monkeypatch.setattr(store, "append_stream_part", lambda *args: False)
    assert not hm.append_stream_part(sid, "content", "结尾", "", "")
    answer = {"role": "assistant", "content": "开头中间后续撤回时结尾"}
    assert submit([question, answer])
    monkeypatch.setattr(store, "append_stream_part", append)
    assert not hm._failed_parts
    restored = store.get_full_messages(sid)
    assert [m["content"] for m in restored] == ["问题", answer["content"]]
    assert not restored[-1].get("_partial")


def test_new_version_prunes_superseded_stream_parts(store):
    repo = store.session_repo
    conn = store._db._conn
    record = {"session_id": "parts", "messages": [{"role": "user", "content": "问"}]}
    assert repo.save(record)
    assert store.append_stream_part("parts", "content", "半截", "", "")
    assert conn.execute("SELECT count(*) FROM session_stream_parts WHERE session_id='parts'").fetchone()[0] == 1
    # 无新版本的保存必须保留当前版本片段，否则崩溃恢复会丢未完成回复
    assert repo.save(record)
    assert conn.execute("SELECT count(*) FROM session_stream_parts WHERE session_id='parts'").fetchone()[0] == 1
    assert repo.get("parts")["messages"][-1]["_partial"] is True
    # 历史遗留的旧版本片段在无变化保存时一并清掉
    conn.execute(
        "INSERT INTO session_stream_parts(session_id,revision,field,piece,stamp) "
        "VALUES('parts',0,'content','旧','2026-01-01 00:00:00')"
    )
    conn.commit()
    assert repo.save(record)
    assert [r[0] for r in conn.execute("SELECT revision FROM session_stream_parts WHERE session_id='parts'")] == [1]
    # 新版本提交后旧片段随事务删除
    changed = {
        "session_id": "parts",
        "messages": [{"role": "user", "content": "问"}, {"role": "assistant", "content": "答"}],
    }
    assert repo.save(changed)
    assert conn.execute("SELECT count(*) FROM session_stream_parts WHERE session_id='parts'").fetchone()[0] == 0
    assert repo.get("parts")["messages"][-1]["content"] == "答"
    assert not repo.get("parts")["messages"][-1].get("_partial")


def test_lazy_light_assistant_message_survives_consolidate_and_save(store):
    from plugins.session_backend.core.conversation.message_content import consolidate_messages, normalize_message

    repo = store.session_repo
    msgs = [{"role": "user", "content": "q0"}]
    msgs.append({"role": "assistant", "content": "", "reasoning_content": "只有思考"})
    msgs.extend({"role": "user", "content": f"q{i}"} for i in range(1, 6))
    assert repo.save({"session_id": "lazy", "messages": msgs})
    lazy, pending = repo.get_messages_with_lazy_extras("lazy", [])
    assert pending
    light = next(m for m in lazy if "_x_ref" in m)
    assert light["role"] == "assistant" and "reasoning_content" not in light
    kept = normalize_message(light)
    assert kept is not None and kept["_x_idx"] == light["_x_idx"] and kept["_x_ref"] == light["_x_ref"]
    normalized = consolidate_messages(lazy)
    assert len(normalized) == len(msgs)
    assert repo.save({"session_id": "lazy", "messages": [*normalized, {"role": "assistant", "content": "答"}]})
    reopened = repo.get_full_messages("lazy")
    assert len(reopened) == len(msgs) + 1
    assert any(m.get("reasoning_content") == "只有思考" for m in reopened)


def test_compact_session_keeps_recent_versions_and_reclaims_orphans(store):
    repo = store.session_repo
    conn = store._db._conn
    record = {"session_id": "compact", "messages": [{"role": "user", "content": "v0"}]}
    assert repo.save(record)
    for i in range(1, 8):
        record["messages"] = [{"role": "user", "content": f"v{i}"}]
        assert repo.save(record)
    assert conn.execute("SELECT count(*) FROM session_message_events WHERE session_id='compact'").fetchone()[0] == 8
    assert conn.execute("SELECT count(*) FROM session_message_objects WHERE session_id='compact'").fetchone()[0] == 8

    with store._db.atomic_write() as tx:
        deleted = message_log.compact_session(tx, "compact", 8, keep=4)

    assert deleted == 4
    assert conn.execute("SELECT count(*) FROM session_message_events WHERE session_id='compact'").fetchone()[0] == 4
    assert [
        r[0]
        for r in conn.execute("SELECT revision FROM session_message_events WHERE session_id='compact' ORDER BY revision")
    ] == [1, 2, 3, 4]
    assert message_log.revision(conn.execute("SELECT messages FROM sessions WHERE session_id='compact'").fetchone()[0]) == 4
    assert [m["content"] for m in repo.get_full_messages("compact")] == ["v7"]

    # 压缩后继续保存：从新 head 追加，读回一致
    record["messages"] = [{"role": "user", "content": "v8"}]
    assert repo.save(record)
    assert message_log.revision(conn.execute("SELECT messages FROM sessions WHERE session_id='compact'").fetchone()[0]) == 5
    assert [m["content"] for m in repo.get_full_messages("compact")] == ["v8"]


def test_compact_session_renumbers_stream_parts(store):
    repo = store.session_repo
    conn = store._db._conn
    record = {"session_id": "cpart", "messages": [{"role": "user", "content": "q0"}]}
    assert repo.save(record)
    for i in range(1, 6):
        record["messages"] = [{"role": "user", "content": f"q{i}"}]
        assert repo.save(record)
    assert store.append_stream_part("cpart", "content", "半截", "", "")
    with store._db.atomic_write() as tx:
        message_log.compact_session(tx, "cpart", 6, keep=4)

    head = message_log.revision(conn.execute("SELECT messages FROM sessions WHERE session_id='cpart'").fetchone()[0])
    assert head == 4
    assert [r[0] for r in conn.execute("SELECT revision FROM session_stream_parts WHERE session_id='cpart'")] == [4]
    got = repo.get("cpart")["messages"]
    assert got[-1]["_partial"] and got[-1]["content"] == "半截"


def test_compact_all_is_idempotent(store):
    repo = store.session_repo
    for sid in ("a", "b"):
        for i in range(6):
            assert repo.save({"session_id": sid, "messages": [{"role": "user", "content": f"{sid}-{i}"}]})
    with store._db.atomic_write() as tx:
        first = message_log.compact_all(tx, keep=4)
        second = message_log.compact_all(tx, keep=4)
    assert first["sessions"] == 2 and first["deleted_objects"] == 4
    assert second["deleted_objects"] == 0
    assert repo.get_full_messages("a")[-1]["content"] == "a-5"


def test_compact_message_log_once_marks_version_and_page_size(store):
    repo = store.session_repo
    for i in range(8):
        assert repo.save({"session_id": "once", "messages": [{"role": "user", "content": f"m{i}"}]})
    db_path = store._db_path
    # 迁移只在启动同步段（无其他连接）执行：关掉主连接后模拟
    store.close()
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA user_version=0")
        conn.commit()
        store._compact_message_log_once(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
        assert conn.execute("PRAGMA page_size").fetchone()[0] == 65536
        # 再次调用直接跳过（幂等）
        store._compact_message_log_once(conn)
        assert conn.execute("SELECT count(*) FROM session_message_events WHERE session_id='once'").fetchone()[0] == 4
    finally:
        conn.close()


def test_fts_index_updates_on_save_and_delete(store):
    repo = store.session_repo
    conn = store._db._conn
    assert repo.save({"session_id": "fts", "messages": [{"role": "user", "content": "独特关键词 alpha-otter-123"}]})
    hits = message_log.fts_match(conn, "alpha-otter-123")
    assert hits and "fts" in hits
    # 追加消息后新内容可搜
    assert repo.save(
        {
            "session_id": "fts",
            "messages": [
                {"role": "user", "content": "独特关键词 alpha-otter-123"},
                {"role": "assistant", "content": "回答 beta-heron-456"},
            ],
        }
    )
    assert "fts" in (message_log.fts_match(conn, "beta-heron-456") or {})
    # 删除会话 → FTS 行随触发器清理
    assert repo.delete("fts")
    assert not message_log.fts_match(conn, "alpha-otter-123")


def test_fts_backfill_covers_legacy_blob_sessions(store, monkeypatch, tmp_path):
    from plugins.storage_backend.store.serde import serialize

    hm = history(store, monkeypatch, tmp_path)
    conn = store._db._conn
    legacy = [{"role": "user", "content": "旧会话里的独特词 gamma-owl-789"}]
    conn.execute("INSERT INTO sessions(session_id, messages) VALUES(?,?)", ("legacy-fts", serialize(legacy)))
    conn.commit()
    assert message_log.backfill_fts(conn) >= 1
    conn.commit()
    hits = message_log.fts_match(conn, "gamma-owl-789")
    assert hits and "legacy-fts" in hits
    res = hm.search_session_content("gamma-owl-789", session_ids=["legacy-fts"])
    assert res and res[0]["message_index"] == 0
    assert res[0]["message_id"] == message_log.stable_message_id(0, message_log.digest(legacy[0]))


def test_fts_compact_drops_orphan_rows(store):
    repo = store.session_repo
    conn = store._db._conn
    record = {"session_id": "fts-c", "messages": [{"role": "user", "content": "v0 oldword-aaa"}]}
    assert repo.save(record)
    for i in range(1, 8):
        record["messages"] = [{"role": "user", "content": f"v{i} newword-bbb"}]
        assert repo.save(record)
    assert message_log.fts_match(conn, "oldword-aaa")
    with store._db.atomic_write() as tx:
        message_log.compact_session(tx, "fts-c", 8, keep=4)
    assert not message_log.fts_match(conn, "oldword-aaa")
    assert message_log.fts_match(conn, "newword-bbb")


def test_digest_snapshot_recomputes_on_inplace_mutation(store):
    repo = store.session_repo
    conn = store._db._conn
    msgs = [{"role": "user", "content": "原内容"}]
    assert repo.save({"session_id": "snap", "messages": msgs})
    msgs[0]["content"] = "新内容"  # 原地改（同对象）
    assert repo.save({"session_id": "snap", "messages": msgs})
    assert repo.get_full_messages("snap")[0]["content"] == "新内容"
    assert conn.execute("SELECT count(*) FROM session_message_events WHERE session_id='snap'").fetchone()[0] == 2


def test_light_history_across_batches_preserves_order_edits_and_duplicates(store):
    repo = store.session_repo
    sid = "light-batches"
    original = [{"role": "assistant", "content": str(i), "diff": f"补丁{i}", "meta": {"n": i}} for i in range(820)]
    original.insert(410, original[1])
    assert repo.save({"session_id": sid, "messages": original})
    light = repo.get(sid)["messages"]
    assert [m["content"] for m in light] == [m["content"] for m in original]
    assert all(m["_x_idx"] == i and "diff" not in m for i, m in enumerate(light[:-3]))
    assert light[-3:] == original[-3:]
    assert light[1]["_x_ref"] == light[410]["_x_ref"]
    light[410]["meta"]["n"] = True
    assert light[1]["meta"]["n"] is not True
    assert repo.save({"session_id": sid, "messages": light})
    full = repo.get_full_messages(sid)
    assert [m["diff"] for m in full] == [m["diff"] for m in original]
    assert full[410]["meta"]["n"] is True and full[1]["meta"]["n"] is not True
    assert "diff" not in light[410]


def test_dense_refs_with_obsolete_objects_and_missing_extra(store):
    repo = store.session_repo
    sid = "light-obsolete"
    # 按摘要排序后等距取样，确保一个批次内的旧版本数量超出范围扫描上限。
    originals = sorted(
        ({"role": "assistant", "content": str(i), "diff": str(i)} for i in range(600)),
        key=message_log.digest,
    )
    assert repo.save({"session_id": sid, "messages": originals})
    current = originals[::10]
    assert repo.save({"session_id": sid, "messages": current})
    light = repo.get(sid)["messages"]
    assert [m["content"] for m in light] == [m["content"] for m in current]
    assert repo.save({"session_id": sid, "messages": light})
    # 已持有正文快照也必须在事务中核对对象，扩展字段缺失时不能提交新版本。
    with store._db.atomic_write() as conn:
        conn.execute(
            "UPDATE session_message_objects SET extra=NULL WHERE session_id=? AND digest=?",
            (sid, bytes.fromhex(light[-4]["_x_ref"])),
        )
    assert not repo.save({"session_id": sid, "messages": [*light, {"role": "user", "content": "追加"}]})
    assert len(repo.get(sid)["messages"]) == len(current)


def test_light_save_checks_body_per_occurrence_and_preserves_input(store):
    repo = store.session_repo
    original = {"role": "assistant", "content": "答", "meta": {"n": 1}, "diff": "补丁"}
    tail = [{"role": "user", "content": str(i)} for i in range(3)]
    assert repo.save({"session_id": "edit", "messages": [original, original, *tail]})
    light = repo.get("edit")["messages"]
    ref = light[0]["_x_ref"]
    assert repo.save({"session_id": "edit", "messages": light})
    # 正文嵌套编辑，True 和 1 在 Python 中相等，在 JSON 中必须区分。
    light[1]["meta"]["n"] = True
    assert repo.save({"session_id": "edit", "messages": light})
    assert light[0]["_x_ref"] == light[1]["_x_ref"] == ref
    assert "diff" not in light[1]
    result = repo.get_full_messages("edit")
    assert result[0]["meta"]["n"] is not True
    assert result[1]["meta"]["n"] is True
    assert result[0]["diff"] == result[1]["diff"] == "补丁"
    # 主动移除引用后，同样的正文不得命中上次带扩展字段的摘要。
    assert repo.save({"session_id": "edit", "messages": [{"role": "assistant", "content": "答", "meta": {"n": 1}}]})
    assert "diff" not in repo.get_full_messages("edit")[0]


def test_missing_light_ref_aborts_after_compaction_even_when_cached(store):
    repo = store.session_repo
    original = {"role": "assistant", "content": "原文", "reasoning_content": "原始思考"}
    tail = [{"role": "user", "content": str(i)} for i in range(3)]
    assert repo.save({"session_id": "removed", "messages": [original, *tail]})
    light = repo.get("removed")["messages"]
    assert repo.save({"session_id": "removed", "messages": light})
    with store._db.atomic_write() as conn:
        head = message_log.append_change(
            conn,
            "removed",
            1,
            [message_log.digest(m) for m in [original, *tail]],
            [message_log.digest(m) for m in tail],
            tail,
            (),
        )
        message_log.compact_session(conn, "removed", head, keep=1)
    assert not repo.save({"session_id": "removed", "messages": light})
    assert repo.get_full_messages("removed") == tail


def test_digest_snapshot_limits_do_not_hide_edits(store, monkeypatch):
    from plugins.storage_backend.store import session_repository

    monkeypatch.setattr(session_repository, "_DIGEST_SNAPSHOT_BYTES", 160)
    monkeypatch.setattr(session_repository, "_DIGEST_SNAPSHOT_ITEM_BYTES", 90)
    repo = store.session_repo
    messages = [{"role": "assistant", "content": "x" * size, "meta": {"n": i}} for i, size in enumerate([8, 100, 8, 8])]
    assert repo.save({"session_id": "budget", "messages": messages})
    snapshot, _, weights = repo._digest_snapshot["budget"]
    assert sum(weights) <= 160
    assert snapshot[1] is None and snapshot[-1] is None
    for message in messages:
        message["meta"]["n"] += 1
    assert repo.save({"session_id": "budget", "messages": messages})
    assert repo.get_full_messages("budget") == messages


def test_exit_retries_only_missing_fragments_before_marking_clean(store, monkeypatch, tmp_path):
    hm = history(store, monkeypatch, tmp_path)
    monkeypatch.setattr(HistoryManager, "_instance", hm)
    hm.save_session([{"role": "user", "content": "问题"}], session_id="last")
    append = store.append_stream_part
    assert hm.append_stream_part("last", "content", "开头", "", "")
    monkeypatch.setattr(store, "append_stream_part", lambda *args: False)
    assert not hm.append_stream_part("last", "content", "中间", "", "")
    assert not hm.append_stream_part("last", "content", "结尾", "", "")
    flag = tmp_path / "clean_shutdown.flag"
    assert not SessionStore.mark_clean_shutdown()
    assert not flag.exists()
    monkeypatch.setattr(store, "append_stream_part", append)
    assert SessionStore.mark_clean_shutdown()
    assert flag.exists()
    assert store.get_full_messages("last")[-1]["content"] == "开头中间结尾"
    assert not hm._failed_parts


def test_locked_database_recovers_pending_sessions_and_fragments_once(store, monkeypatch, tmp_path):
    import time

    hm = history(store, monkeypatch, tmp_path)
    monkeypatch.setattr(HistoryManager, "_instance", hm)
    hm.save_session([{"role": "user", "content": "问题"}], session_id="last")
    assert hm.append_stream_part("last", "content", "开头", "", "")
    db = store._db._conn
    locker = sqlite3.connect(store._db_path)
    try:
        db.execute("PRAGMA busy_timeout=1")
        locker.execute("BEGIN IMMEDIATE")
        assert not hm.append_stream_part("last", "content", "结尾", "", "")
        with pytest.raises(OSError):
            hm.save_session([{"role": "user", "content": "新会话"}], session_id="new")
        assert not hm.append_stream_part("new", "content", "新回复", "", "")
        db.execute("PRAGMA busy_timeout=5000")
        start = time.monotonic()
        assert not SessionStore.mark_clean_shutdown()
        assert time.monotonic() - start < 1.5
        assert not (tmp_path / "clean_shutdown.flag").exists()
    finally:
        locker.close()
    backups = {path: path.read_bytes() for path in (tmp_path / "pending-sessions").glob("*.pending")}
    assert len(backups) == 2
    store.close()
    reopened = SessionStore(str(tmp_path))
    assert reopened.get_full_messages("last")[-1]["content"] == "开头结尾"
    assert [m["content"] for m in reopened.get_full_messages("new")] == ["新会话", "新回复"]
    assert not any(path.exists() for path in backups)
    # 模拟补交后、删除恢复文件前进程退出。后续即使会话已编辑也不允许覆盖。
    assert reopened.append_stream_part("last", "content", "新内容", "", "")
    for path, data in backups.items():
        path.write_bytes(data)
    reopened.close()
    reopened = SessionStore(str(tmp_path))
    assert reopened.get_full_messages("last")[-1]["content"] == "开头结尾新内容"
    assert [m["content"] for m in reopened.get_full_messages("new")] == ["新会话", "新回复"]


@pytest.mark.parametrize("raises", [True, False])
def test_retry_retains_only_unconfirmed_suffix(store, monkeypatch, tmp_path, raises):
    hm = history(store, monkeypatch, tmp_path)
    seen = []

    def write(sid, field, text, model, config):
        if text == "2" and len(seen) == 2:
            seen.append("failed")
            if raises:
                raise OSError("busy")
            return False
        seen.append(text)
        return True

    monkeypatch.setattr(store, "append_stream_part", write)
    hm._failed_parts["retry"] = [("content", str(i), "", "") for i in range(5)]
    assert not hm._commit_pending("retry", schedule_retry=False)
    assert hm._commit_pending("retry", schedule_retry=False)
    assert seen == ["0", "1", "failed", "2", "3", "4"]
    assert not hm._failed_parts


def test_late_runner_snapshot_cannot_undo_save_delete_or_clear(store, monkeypatch, tmp_path):
    hm = history(store, monkeypatch, tmp_path)
    old = [dict(role="user", content="提问")]
    latest = old + [dict(role="assistant", content="最终回复")]
    hm.save_session(old, session_id="s")

    def late():
        hm.update_session_by_id("s", old)

    ticket = hm.reserve_snapshot("s")
    assert hm.update_session_by_id("s", latest)
    assert not hm.commit_snapshot("s", ticket, late)
    assert store.get_full_messages("s")[-1]["content"] == "最终回复"
    ticket = hm.reserve_snapshot("s")
    assert hm.save_cleared_session("s")
    assert not hm.commit_snapshot("s", ticket, late)
    assert not store.get_full_messages("s")
    ticket = hm.reserve_snapshot("s")
    assert hm.delete_history_by_id("s")
    assert not hm.commit_snapshot("s", ticket, lambda: hm.save_session(old, session_id="s"))
    assert not store.get_session("s")


def test_next_snapshot_survives_write_already_in_progress(store, monkeypatch, tmp_path):
    hm = history(store, monkeypatch, tmp_path)
    # 模拟热更新前已构造的实例，第一次调用是同步写入。
    hm.__dict__.pop("_write_state", None)
    assert hm.save_session([dict(role="user", content="热更新")], session_id="s")
    first = hm.reserve_snapshot("s")
    queue = []

    def write_first():
        queue.append(hm.reserve_snapshot("s"))
        hm.save_session([dict(role="user", content="第一条")], session_id="s")

    assert hm.commit_snapshot("s", first, write_first)
    last = [dict(role="user", content="第一条"), dict(role="assistant", content="第二条")]
    assert hm.commit_snapshot("s", queue.pop(), lambda: hm.update_session_by_id("s", last))
    assert len(store.get_full_messages("s")) == 2


@pytest.mark.parametrize("operation", ["pin", "rename", "compact", "ordinary"])
def test_exit_recovery_does_not_replace_later_edits(store, tmp_path, monkeypatch, operation):
    from datetime import datetime

    from plugins.storage_backend.store import session_repository

    class SameSecond(datetime):
        @classmethod
        def now(cls):
            return cls(2026, 12, 31, 9, 10, 11)

    def record(text):
        return {"session_id": "s", "title": "old", "messages": [{"role": "user", "content": text}]}

    monkeypatch.setattr(session_repository, "datetime", SameSecond)
    repo = store.session_repo
    keep = session_repository._AUTO_COMPACT_KEEP
    for i in range(keep):
        assert repo.save(record(f"initial-{i}"))
    store._backup_pending({"s": (record("backup"), [])})
    if operation == "pin":
        assert repo.update_pinned("s", True)
    elif operation == "rename":
        assert repo.rename_session("s", "manual", manual=True)
    else:
        if operation == "compact":
            # 归并后恰好回到备份时的版本号，时间戳也不变。
            for i in range(keep, session_repository._AUTO_COMPACT_EVENTS):
                assert repo.save(record(f"later-{i}"))
        assert repo.save(record("newer"))
    store.close()
    reopened = SessionStore(str(tmp_path))
    try:
        row = reopened._db._conn.execute("SELECT pinned,title FROM sessions WHERE session_id='s'").fetchone()
        assert bool(row[0]) == (operation == "pin")
        assert row[1] == ("manual" if operation == "rename" else "old")
        expected = "newer" if operation in ("compact", "ordinary") else f"initial-{keep - 1}"
        assert reopened.get_full_messages("s")[0]["content"] == expected
        assert len(list((tmp_path / "pending-sessions").glob("*.conflict"))) == 1
    finally:
        reopened.close()


@pytest.mark.parametrize("legacy", [False, True])
def test_exit_recovery_requires_matching_stream_contents(store, tmp_path, monkeypatch, legacy):
    import hashlib

    repo = store.session_repo
    assert repo.save({"session_id": "s", "messages": [{"role": "user", "content": "问题"}]})
    assert store.append_stream_part("s", "content", "开头", "", "")
    db = store._db._conn
    if legacy:
        raw, updated, part = db.execute(
            """SELECT messages, updated_at, (SELECT MAX(id) FROM session_stream_parts WHERE session_id='s')
               FROM sessions WHERE session_id='s'"""
        ).fetchone()
        monkeypatch.setattr(repo, "exit_version", lambda sid: [hashlib.sha256(raw).hexdigest(), updated, part])
    store._backup_pending({"s": (None, [("content", "旧结尾", "", "")])})
    if not legacy:
        # 相同的片段编号、消息版本、时间戳，不同的正文。
        with store._db.atomic_write() as conn:
            conn.execute("UPDATE session_stream_parts SET piece='新开头' WHERE session_id='s'")
    store.close()
    reopened = SessionStore(str(tmp_path))
    try:
        assert reopened.get_full_messages("s")[-1]["content"] == ("开头" if legacy else "新开头")
        assert len(list((tmp_path / "pending-sessions").glob("*.conflict"))) == 1
    finally:
        reopened.close()
