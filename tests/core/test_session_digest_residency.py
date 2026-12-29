"""对照 SQLite 中的消息版本，检查快照压紧、淘汰与失败重试。"""

import sqlite3
from contextlib import closing

import orjson
import pytest

from plugins.session_storage.store import message_log, session_repository
from tests.core.test_message_log import store as store_fixture


@pytest.fixture
def repo(store_fixture):
    return store_fixture.session_repo


def _events(repo, sid):
    return repo._db._conn.execute("SELECT count(*) FROM session_message_events WHERE session_id=?", (sid,)).fetchone()[
        0
    ]


def test_complex_snapshot_detects_nested_edits_and_survives_reopen(repo):
    files = [{"file": str(i), "n": i} for i in range(250)]
    original = {"role": "assistant", "content": "结果", "arguments": {"files": files}}
    session = {"session_id": "large", "messages": [original]}
    assert repo.save(session)
    first = repo._digest_snapshot["large"][0][0]
    assert isinstance(first, session_repository._PackedSnapshot)
    assert orjson.loads(first.raw) == original
    assert repo.save(session)
    assert repo._digest_snapshot["large"][0][0] is first
    assert _events(repo, "large") == 1

    # Python 字典相等不能区分 True 和 1，规范化 JSON 必须区分。
    files[1]["n"] = True
    assert repo.save(session)
    files[-1]["file"] = "rename"
    assert repo.save(session)
    assert _events(repo, "large") == 3
    reopened = session_repository.SessionRepository(repo._db)
    full = reopened.get_full_messages("large")
    assert full[0]["arguments"]["files"][1]["n"] is True
    assert full == [original]
    assert reopened.save(session)
    assert _events(repo, "large") == 3


def test_light_and_full_snapshots_never_alias_one_another(repo, monkeypatch):
    item = {"role": "assistant", "content": "结果", "diff": "补丁", "meta": list(range(200))}
    tail = [{"role": "user", "content": str(i)} for i in range(3)]
    assert repo.save({"session_id": "swap", "messages": [item, *tail]})
    light = repo.get("swap")["messages"]
    marker = light[0]["_x_ref"]
    before = message_log.canonical_bytes(light)
    serialized = []
    encode = message_log.canonical_bytes

    def track(message):
        body = encode(message)
        serialized.append(body)
        return body

    monkeypatch.setattr(message_log, "canonical_bytes", track)
    assert repo.save({"session_id": "swap", "messages": light})
    body = repo._digest_snapshot["swap"][0][0]
    assert isinstance(body, bytes)
    assert body in serialized
    assert all(body is not candidate for candidate in serialized)
    assert repo.save({"session_id": "swap", "messages": light})
    assert repo._digest_snapshot["swap"][0][0] is body
    assert encode(light) == before
    assert _events(repo, "swap") == 1

    # 删除引用的普通消息具有完全相同的正文，不应继承旧补丁。
    ordinary = {k: v for k, v in light[0].items() if k not in ("_x_ref", "_x_idx")}
    assert repo.save({"session_id": "swap", "messages": [ordinary, *tail]})
    assert "diff" not in repo.get_full_messages("swap")[0]
    assert isinstance(repo._digest_snapshot["swap"][0][0], session_repository._PackedSnapshot)
    assert repo.save({"session_id": "swap", "messages": light})
    assert light[0]["_x_ref"] == marker
    assert repo.get_full_messages("swap")[0]["diff"] == "补丁"
    assert _events(repo, "swap") == 3


def test_baseline_eviction_replays_only_committed_messages(repo, monkeypatch):
    monkeypatch.setattr(session_repository, "_BASELINE_DIGEST_LIMIT", 4)

    def save(sid, count):
        messages = [{"role": "user", "content": f"{sid}-{i}"} for i in range(count)]
        assert repo.save({"session_id": sid, "messages": messages})
        return messages

    save("a", 2)
    save("b", 2)
    save("a", 2)
    save("c", 2)
    assert list(repo._content_hash_cache) == ["a", "c"]
    assert list(repo._digest_snapshot) == ["a", "c"]
    save("b", 2)
    assert _events(repo, "b") == 1
    current = save("b", 3)
    assert _events(repo, "b") == 2
    assert repo.get_full_messages("b") == current
    save("long", 8)
    assert list(repo._content_hash_cache) == ["long"]
    save("long", 8)
    assert _events(repo, "long") == 1
    save("a", 2)
    assert list(repo._content_hash_cache) == ["a"]
    assert _events(repo, "a") == 1


def test_rollback_discards_uncommitted_snapshot_and_allows_retry(repo, monkeypatch):
    first = {"role": "user", "content": "before"}
    record = {"session_id": "retry", "messages": [first]}
    assert repo.save(record)
    record["messages"].append({"role": "assistant", "content": "after", "arguments": list(range(200))})
    append = message_log.append_change

    def fail_after_append(*args, **kwargs):
        append(*args, **kwargs)
        raise sqlite3.OperationalError("simulated commit failure")

    with monkeypatch.context() as patch:
        patch.setattr(message_log, "append_change", fail_after_append)
        assert not repo.save(record)
    assert "retry" not in repo._content_hash_cache and "retry" not in repo._digest_snapshot
    assert repo.get_full_messages("retry") == [first]
    assert _events(repo, "retry") == 1
    assert repo.save(record)
    assert repo.get_full_messages("retry") == record["messages"]
    assert _events(repo, "retry") == 2


@pytest.mark.parametrize("lookup_failed", [False, True])
def test_mixed_legacy_refs_and_blocks_keep_original_positions(repo, monkeypatch, lookup_failed):
    messages = [{"role": "assistant", "content": str(i), "diff": f"diff-{i}"} for i in range(8)]
    sid = "legacy-mixed"
    assert repo.save({"session_id": sid, "messages": messages})
    light = repo.get(sid)["messages"]
    light[2].pop("_x_ref")
    light[4].pop("_x_ref")
    light[1]["diff"] = "已编辑"
    light[-1]["content"] = [{"type": "text", "text": "文本块"}]
    changed = [light[4], light[-1], light[1], light[0], light[2], light[3], *light[5:7]]
    before = orjson.dumps(changed)
    if lookup_failed:
        monkeypatch.setattr(repo, "load_extras_for_session", lambda *_: None)
    assert repo.save({"session_id": sid, "messages": changed})
    assert orjson.dumps(changed) == before
    saved = repo.get_full_messages(sid)
    assert saved[1]["content"] == [{"type": "text", "text": "文本块"}]
    assert [m["diff"] for m in saved] == [
        "diff-4",
        "diff-7",
        "已编辑",
        "diff-0",
        "diff-2",
        "diff-3",
        "diff-5",
        "diff-6",
    ]


def test_prefix_reuse_checks_mutations_before_edit_append_and_truncate(repo):
    messages = [{"role": "user", "content": str(i), "meta": {"tags": [i]}} for i in range(8)]

    def verify():
        assert repo._compute_digests("prefix", messages, {}) == [message_log.digest(m) for m in messages]

    verify()
    messages[1]["meta"]["tags"].append("新")
    messages[-1]["content"] = "尾部编辑"
    verify()
    messages.append({"role": "assistant", "content": "追加"})
    verify()
    messages[0]["content"] = "开头"
    del messages[4:]
    verify()
    del messages[1:]
    verify()
    messages.clear()
    verify()
    messages.extend([{"role": "user", "content": "新对话"}])
    verify()


@pytest.mark.parametrize("old,new", [(True, 1), (1, True), (1.0, 1), (1, 1.0), (0.0, -0.0), (0, False)])
def test_small_snapshot_preserves_json_number_types(repo, old, new):
    item = {"role": "assistant", "content": "结果", "meta": {"values": [old]}}
    batch = {"session_id": "number", "messages": [item, {"role": "user", "content": "继续"}]}
    assert repo.save(batch)
    item["meta"]["values"][0] = new
    assert repo.save(batch)
    assert repo.save(batch)
    assert _events(repo, "number") == 2
    assert message_log.digest(repo.get_full_messages("number")[0]) == message_log.digest(item)


@pytest.mark.parametrize("external", [False, True])
def test_compaction_reusing_head_invalidates_cached_baseline(store_fixture, external):
    repo = store_fixture.session_repo
    sid = "shared"
    first = {"role": "user", "content": "先前版本"}
    changed = {"role": "user", "content": "另一写入方"}
    assert repo.save({"session_id": sid, "messages": [first]})

    def replace_and_compact(conn):
        head = message_log.append_change(
            conn, sid, 1, [message_log.digest(first)], [message_log.digest(changed)], [changed], ()
        )
        message_log.compact_session(conn, sid, head, keep=1)

    if external:
        with closing(sqlite3.connect(store_fixture._db_path)) as writer, writer:
            replace_and_compact(writer)
    else:
        with repo._db.atomic_write() as writer:
            replace_and_compact(writer)

    # 两次看到的日志版本号都是 1。撤销到旧正文并追加时，不能只写尾部的差量。
    assert _events(repo, sid) == 1
    expected = [first, {"role": "assistant", "content": "继续"}]
    assert repo.save({"session_id": sid, "messages": expected})
    assert repo.get_full_messages(sid) == expected
    assert _events(repo, sid) == 2


def test_repeated_dense_save_validates_extras_without_reading_bodies(repo, monkeypatch):
    sid = "validated"
    original = [{"role": "assistant", "content": str(i), "diff": f"补丁{i}"} for i in range(90)]
    original[4] = original[3]
    assert repo.save({"session_id": sid, "messages": original})
    light = repo.get(sid)["messages"]
    assert repo.save({"session_id": sid, "messages": light})
    # 已缓存的重复引用分开检查，修改其中一项只读回对应的扩展字段。
    light[4]["content"] = "新内容"
    with monkeypatch.context() as patch:
        patch.setattr(message_log, "light_bodies", lambda *_: pytest.fail("不应重新取回全部正文"))
        assert repo.save({"session_id": sid, "messages": light})
    assert repo.get_full_messages(sid)[3:5] == [
        {**original[3], "_x_idx": 3},
        {**original[4], "_x_idx": 4, "content": "新内容"},
    ]
    assert repo.save({"session_id": sid, "messages": light})
    with repo._db.atomic_write() as conn:
        conn.execute(
            "UPDATE session_message_objects SET extra=NULL WHERE session_id=? AND digest=?",
            (sid, bytes.fromhex(light[8]["_x_ref"])),
        )
    assert not repo.save({"session_id": sid, "messages": light})
    assert _events(repo, sid) == 2
