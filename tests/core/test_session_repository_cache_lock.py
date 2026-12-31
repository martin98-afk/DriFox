# -*- coding: utf-8 -*-
"""SessionRepository._content_hash_cache 线程安全测试

回归保护：避免多线程并发 save 时因裸 dict 出现脏命中 / 丢失更新。
"""

import threading
from unittest.mock import MagicMock

import pytest


def _make_repo():
    """构造一个最小可用的 SessionRepository，绕过数据库初始化。"""
    from plugins.storage_backend.store.session_repository import SessionRepository

    # 模拟 db_manager，is_initialized 返回 True 让 save 进入主流程
    db = MagicMock()
    db.is_connected = True
    repo = SessionRepository(db)
    return repo, db


def test_content_hash_cache_lock_exists():
    """回归保护：_cache_lock 必须存在（避免忘记加锁）。"""
    repo, _ = _make_repo()
    assert hasattr(repo, "_cache_lock"), "SessionRepository 必须有 _cache_lock 保护 _content_hash_cache"
    # 必须是锁对象
    assert hasattr(repo._cache_lock, "acquire"), "_cache_lock 必须是锁"


@pytest.fixture
def sqlite_repo(tmp_path, monkeypatch):
    from plugins.storage_backend.store.session_store import SessionStore
    from plugins.storage_backend.utils.db_manager import DatabaseManager

    monkeypatch.setattr(SessionStore, "_instance", None)
    monkeypatch.setattr(DatabaseManager, "_instance", None)
    monkeypatch.setattr(SessionStore, "_start_background_maintenance", lambda *args: None)
    store = SessionStore(str(tmp_path))
    try:
        yield store.session_repo
    finally:
        store.close()


def test_concurrent_save_with_unchanged_content_does_not_corrupt_cache(sqlite_repo):
    """并发保存相同内容只产生一条消息事件。"""
    repo = sqlite_repo
    session = {
        "session_id": "s1",
        "title": "T",
        "project": "P",
        "messages": [{"role": "user", "content": "hi"}],
        "system_prompt": "",
        "compaction_state": {},
        "compaction_cache": {},
        "message_count": 1,
        "user_edited_title": False,
        "worktree_path": "",
        "preview": "",
        "context_usage": 0,
        "last_api_prompt_tokens": 0,
        "last_api_message_count": 0,
    }

    errors = []

    def worker():
        try:
            for _ in range(50):
                assert repo.save(session)
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"并发 save 出现异常: {errors}"
    # 缓存必须有一致的 key
    assert "s1" in repo._content_hash_cache
    assert repo._db._conn.execute("SELECT COUNT(*) FROM session_message_events").fetchone()[0] == 1


def test_save_returns_true_for_unchanged_content(sqlite_repo):
    """相同快照不重写消息、元数据或索引。"""
    repo = sqlite_repo
    session = {
        "session_id": "s2",
        "title": "T",
        "project": "P",
        "messages": [{"role": "user", "content": "hi"}],
        "system_prompt": "",
        "compaction_state": {},
        "compaction_cache": {},
        "message_count": 1,
        "user_edited_title": False,
        "worktree_path": "",
        "preview": "",
        "context_usage": 0,
        "last_api_prompt_tokens": 0,
        "last_api_message_count": 0,
    }

    assert repo.save(session) is True
    conn = repo._db._conn
    assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 1
    changes = conn.total_changes
    assert repo.save(session) is True
    assert conn.total_changes == changes


def test_get_invalidates_cache_atomically():
    """get() 必须失效缓存（之前是裸 pop，加锁后行为不变）。"""
    repo, db = _make_repo()
    db.execute_sql.return_value = (True, [{"session_id": "s3", "title": "T", "messages": "[]"}])

    # 预填缓存
    repo._content_hash_cache["s3"] = (1, 12345)
    # 反序列化 messages 字段为空列表
    from plugins.storage_backend.store import serde

    db.execute_sql.return_value = (True, [{
        "session_id": "s3",
        "title": "T",
        "project": "P",
        "messages": serde.serialize([]),
        "system_prompt": "",
        "compaction_state": serde.serialize({}),
        "compaction_cache": serde.serialize({}),
        "message_count": 0,
        "user_edited_title": 0,
        "worktree_path": "",
        "preview": "",
        "context_usage": 0,
        "last_api_prompt_tokens": 0,
        "last_api_message_count": 0,
        "created_at": "2025-01-01 00:00:00",
        "updated_at": "2025-01-01 00:00:00",
    }])

    result = repo.get("s3")
    assert result["session_id"] == "s3"
    # 缓存被失效
    assert "s3" not in repo._content_hash_cache
