"""历史检索和用量汇总的边界条件。"""

from datetime import date

import pytest

from plugins.storage_backend.store import session_search
from plugins.storage_backend.store.serde import serialize
from plugins.storage_backend.utils import token_usage_stats as stats
from tests.core.test_storage_engine_fast_paths import history as history, msg, put


def test_usage_ranking_after_removing_first_day(history, monkeypatch):
    engine = history._session_store
    monkeypatch.setattr(stats, "_get_db", lambda: engine.store._db)
    monkeypatch.setattr(stats, "_get_engine", lambda: engine)
    stats.clear_cache()
    try:
        replies = [
            msg("回复", "assistant", timestamp=f"2026-12-0{i}", model_name="M", token_usage={"input": 20, "output": i})
            for i in (1, 2)
        ]
        today = date(2026, 12, 3)
        put(history, "rank", replies)
        assert stats.load_daily_usage(today)["models"] == [["M", 43, 40, 3]]
        put(history, "rank", replies[1:])
        assert stats.load_daily_usage(today)["models"] == [["M", 22, 20, 2]]
        assert engine.delete_session("rank")
        assert stats.load_daily_usage(today)["models"] == []
    finally:
        stats.clear_cache()


@pytest.mark.parametrize("fallback", [False, True])
def test_cancel_in_legacy_blob(history, monkeypatch, fallback):
    engine = history._session_store
    if fallback:
        monkeypatch.setattr(engine, "search_session_content", lambda *args, **kwargs: None)
    messages = [msg("old needle"), *[msg("miss")] * 100]
    with engine.store._db.atomic_write() as conn:
        conn.execute("INSERT INTO sessions(session_id,messages) VALUES(?,?)", ("legacy", serialize(messages)))
        conn.execute("INSERT INTO session_search_pending VALUES(?)", ("legacy",))

    visited = []
    original = session_search.make_hit

    def track(sid, index, *args):
        visited.append(index)
        return original(sid, index, *args)

    monkeypatch.setattr(session_search, "make_hit", track)
    assert history.search_session_content("needle", session_ids=["legacy"], is_cancelled=lambda: bool(visited)) == []
    assert visited == [100]


@pytest.mark.parametrize("needle", ["request", "123", "不存在", "missing"])
def test_ascii_history_across_block_boundary(needle):
    class LongLog(str):
        def casefold(self):
            pytest.fail("长日志不能整段复制后再搜索")

    text = LongLog(">" * (session_search._SEARCH_BLOCK - 2) + "ReQuest-123" + "<" * 50_000)
    hit = session_search.make_hit("ascii", 3, "ref", msg(text), needle)
    offset = str.casefold(text).find(needle)
    if offset == -1:
        assert hit is None
    else:
        assert hit["match_offset"] == offset
        assert needle in hit["snippet"].casefold()


def test_search_snippet_uses_first_literal_after_expanding_characters():
    text = "ß" * 500 + "第一次 Straße" + "." * 490 + "第二次 STRASSE"
    hit = session_search.make_hit("unicode", 1, None, msg(text), "strasse")
    assert hit["match_offset"] == text.casefold().index("strasse")
    assert "第一次 Straße" in hit["snippet"] and "第二次" not in hit["snippet"]


def test_frequent_phrase_in_other_sessions_keeps_search_scoped(history, monkeypatch):
    from plugins.storage_backend.store import message_log

    put(history, "early", [msg("common phrase")])
    put(history, "other", [msg(f"common phrase {i}") for i in range(2500)])
    put(history, "late", [msg("common phrase")] + [msg("miss")] * 8)
    put(history, "undone", [msg("common phrase")])
    put(history, "undone", [msg("edited")])

    outside = []
    original = message_log.search_candidates

    def track(*args, **kwargs):
        for sid, key in original(*args, **kwargs):
            if sid == "other":
                outside.append(key)
            yield sid, key

    monkeypatch.setattr(message_log, "search_candidates", track)
    ids = ["late", "missing", "early", "undone"]
    hits = history.search_session_content("common phrase", session_ids=ids)
    assert [(hit["session_id"], hit["message_index"]) for hit in hits] == [("late", 0), ("early", 0)]
    assert len(outside) < 1000


def test_team_snapshots_merge_profile_changes_without_losing_unopened_members(history, monkeypatch):
    import json

    records = [
        {
            "session_id": profile,
            "team_run_id": "job",
            "agent_name": "build",
            "team_members": json.dumps(
                [
                    {"agent_name": "build", "window_id": "w1", "model_profile": profile},
                    {"agent_name": "review", "window_id": "w2", "model_profile": profile},
                    {"agent_name": "review", "window_id": "w3"},
                    "build",
                    "plan",
                ]
            ),
        }
        for profile in ("new", "old")
    ]
    monkeypatch.setattr(history, "get_team_first_question", lambda _: "任务")
    (group,) = history._merge_team_lightweight(records)
    assert group["agent_names"] == ["build", "review", "plan"]
    assert group["member_count"] == 4
    assert [(m["agent_name"], m["window_id"]) for m in group["members"]] == [
        ("build", "w1"),
        ("review", "w2"),
        ("review", "w3"),
        ("plan", ""),
    ]


def test_resaving_evicted_session_keeps_only_unspecified_fields(history):
    history._history_limit = 1
    fields = {
        "team_run_id": "job",
        "team_name": "team",
        "agent_name": "build",
        "team_members": '["build"]',
        "project": "work",
        "pinned": True,
        "metadata": {"model": "chosen"},
        "last_api_prompt_tokens": 150,
        "last_api_prompt_from_usage": False,
    }
    assert history.save_session([msg("first")], session_id="a", **fields)
    assert history.save_session([msg("other")], session_id="b")
    assert history.peek_session_record("a") is None
    assert history.save_session([msg("again")], session_id="a")
    header = history._session_store.get_session_header("a")
    assert {key: header[key] for key in fields} == fields
    assert history.save_session([msg("clear")], session_id="a", team_run_id="", pinned=False, metadata={})
    header = history._session_store.get_session_header("a")
    assert header["team_run_id"] == "" and not header["pinned"] and header["metadata"] == {}
