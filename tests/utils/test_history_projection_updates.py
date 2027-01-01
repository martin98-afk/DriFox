"""历史列表在后台保存、回填和释放正文时仍须与重新投影一致。"""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from tests.utils.test_history_manager import _FakeSessionStore, _lightweight_session, _make_manager


@pytest.fixture
def manager(monkeypatch, tmp_path):
    instance = _make_manager(monkeypatch, tmp_path)
    instance._history_loaded = True
    instance._history_limit = 5
    instance._history_sessions = [
        dict(_lightweight_session(i), project="AB"[i % 2], pinned=i == 4) for i in reversed(range(5))
    ]
    monkeypatch.setattr(instance, "_schedule_save", lambda _: None)
    monkeypatch.setattr(instance, "_persist_session", lambda _: None)
    return instance


def _read(manager, merge=False, project=None):
    return manager.get_history_list(project, merge_team=merge, sync_db=False)


def _assert_matches_rebuild(manager):
    keys = [(merge, project) for merge in (True, False) for project in (None, "A", "B")]
    incremental = [_read(manager, *key) for key in keys]
    manager._mark_cache_dirty()
    assert incremental == [_read(manager, *key) for key in keys]


def _messages(stamp):
    return [{"role": "user", "timestamp": stamp, "content": "更新的预览"}]


def test_projection_matches_eviction_equal_stamp_and_older_update(manager):
    _assert_matches_rebuild(manager)
    original = _read(manager, merge=True)
    stamp = original[0]["last_time"]
    assert manager.update_session_by_id("session-2", _messages(stamp), system_prompt="")
    moved = _read(manager, merge=True)
    assert [row["session_id"] for row in moved] == ["session-2", "session-4", "session-3", "session-1", "session-0"]
    assert moved[1] is original[0] and moved[1]["pinned"]
    assert original[2]["preview"] != moved[0]["preview"]
    _assert_matches_rebuild(manager)
    manager.save_session(_messages(stamp), session_id="new", project="B", system_prompt="")
    assert _read(manager)[0]["session_id"] == "new"
    assert manager.peek_session_record("session-0") is None
    _assert_matches_rebuild(manager)
    assert manager.update_session_by_id("session-4", _messages("2024-01-02 00:00:00"), system_prompt="")
    assert _read(manager, merge=True)[-1]["session_id"] == "session-4"
    _assert_matches_rebuild(manager)


def test_update_with_team_and_project_filters(manager):
    for i in (0, 2):
        manager.peek_session_record(f"session-{i}").update(team_run_id="run", agent_name=f"agent-{i}")
    _assert_matches_rebuild(manager)
    grouped = _read(manager, merge=True)
    assert len(grouped) == 4 and sum(bool(row.get("team_merged")) for row in grouped) == 1
    assert manager.update_session_title_by_id("session-1", "普通会话")
    assert manager.set_user_edited_title_by_id("session-1")
    assert manager.update_session_title_by_id("session-2", "成员会话")
    _assert_matches_rebuild(manager)
    assert manager.update_session_by_id("session-3", _messages("2026-07-26 12:00:00"), project="A", system_prompt="")
    _assert_matches_rebuild(manager)
    assert len(_read(manager, project="B")) == 1


@pytest.mark.parametrize("release_all", [False, True])
def test_projection_tracks_fallback_preview_and_message_count(manager, release_all):
    store = _FakeSessionStore([])
    sid = "session-4"
    store.save_session({"session_id": sid, "messages": _messages("2026-07-01 11:10:25"), "message_count": 1})
    manager._session_store = store
    manager._use_sqlite = True
    initial = _read(manager)[0]
    assert manager.get_session_by_session_id(sid, cache_messages=False)["message_count"] == 1
    assert _read(manager)[0] is initial
    assert manager.get_session_by_session_id(sid)["messages"]
    shown = _read(manager)[0]
    assert shown["message_count"] == 1 and shown["preview"] != initial["preview"]
    if release_all:
        assert manager.release_messages_except(set()) == 1
    else:
        assert manager.remove_session(sid)
    assert _read(manager)[0]["preview"] == initial["preview"]
    _assert_matches_rebuild(manager)


def test_slow_reader_does_not_republish_old_title(manager, monkeypatch):
    captured, resume = Event(), Event()
    project = manager._to_lightweight_entry

    def slow_projection(record):
        row = project(record)
        if not captured.is_set():
            captured.set()
            assert resume.wait(5)
        return row

    monkeypatch.setattr(manager, "_to_lightweight_entry", slow_projection)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(_read, manager)
        try:
            assert captured.wait(5)
            assert manager.update_session_title_by_id("session-4", "新标题")
            assert _read(manager)[0]["title"] == "新标题"
        finally:
            resume.set()
        assert future.result(timeout=5)[0]["title"] != "新标题"
    assert _read(manager)[0]["title"] == "新标题"


def test_mixed_projection_reuses_ordinary_rows_and_refreshes_team_details(manager, monkeypatch):
    from types import SimpleNamespace

    from plugins.storage_backend import dependencies

    info = {"title": "旧标题", "preview": "旧首问"}
    monkeypatch.setattr(
        dependencies, "teams", lambda: SimpleNamespace(get_team_title_for_run_id=lambda _: info["title"])
    )
    monkeypatch.setattr(manager, "get_team_first_question", lambda _: info["preview"])
    for i in (0, 2):
        manager.peek_session_record(f"session-{i}").update(team_run_id="run", agent_name=f"agent-{i}")
    first = _read(manager, merge=True)
    by_id = {row["session_id"]: row for row in first}
    info.update(title="新标题", preview="新首问")
    assert manager.update_session_title_by_id("session-1", "普通会话")
    assert manager.set_user_edited_title_by_id("session-1")
    assert manager.update_session_by_id("session-3", _messages(first[0]["last_time"]), system_prompt="")
    assert _read(manager, project="A") and _read(manager, merge=True, project="B")
    assert len(manager.get_history_list(with_messages=True, merge_team=True)) == 5
    current = _read(manager, merge=True)
    assert [row["session_id"] for row in current] == ["session-3", "session-4", "session-2", "session-1"]
    assert current[1] is by_id["session-4"]
    assert current[2]["preview"] == "新首问" and current[2]["title"] == "新标题"
    assert current[3]["title"] == "普通会话" and current[3]["user_edited_title"]
    assert by_id["session-2"]["title"] == "旧标题" and by_id["session-2"]["preview"] == "旧首问"
    _assert_matches_rebuild(manager)
    # 最新的普通会话淘汰末尾的团队成员。
    manager.save_session(_messages("2026-09-11 13:15:12"), session_id="new", project="A")
    _assert_matches_rebuild(manager)
    assert next(row for row in _read(manager, True) if row.get("team_merged"))["member_count"] == 1
    assert manager.update_session_by_id("session-2", _messages("2026-09-11 13:15:13"), team_run_id="", system_prompt="")
    _assert_matches_rebuild(manager)
    assert len(_read(manager, True)) == 5


def test_mixed_projection_handles_ties_and_changed_limit(manager):
    for i in range(5):
        row = manager.peek_session_record(f"session-{i}")
        row["last_time"] = "2026-08-03 14:15:16"
        if i in (3, 4):
            row.update(team_run_id="run", agent_name=f"agent-{i}")
    original = _read(manager, merge=True)
    assert manager.update_session_by_id("session-0", _messages(original[0]["last_time"]), system_prompt="")
    _assert_matches_rebuild(manager)
    assert [row["session_id"] for row in _read(manager, True)] == [
        "session-0",
        "session-2",
        "session-1",
        "session-4",
        "session-3",
    ]
    manager._history_limit = 3
    manager.save_session(_messages("2026-09-11 13:15:12"), session_id="new", project="A")
    _assert_matches_rebuild(manager)
    assert len(_read(manager, True)) == 3


def test_slow_team_lookup_cannot_publish_across_rename(manager, monkeypatch):
    for i in (0, 2):
        manager.peek_session_record(f"session-{i}").update(team_run_id="run", agent_name=f"agent-{i}")
    assert _read(manager, merge=True)
    assert manager.update_session_title_by_id("session-1", "旧标题")
    entered, resume = Event(), Event()

    def first_question(run_id):
        entered.set()
        assert resume.wait(5)
        return "团队提问"

    monkeypatch.setattr(manager, "get_team_first_question", first_question)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(_read, manager, True)
        try:
            assert entered.wait(5)
            assert manager.update_session_title_by_id("session-1", "最终标题")
        finally:
            resume.set()
        assert future.result(timeout=5)[-1]["title"] == "旧标题"
    assert _read(manager, merge=True)[-1]["title"] == "最终标题"
    _assert_matches_rebuild(manager)
