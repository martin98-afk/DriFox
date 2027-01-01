# -*- coding: utf-8 -*-
"""HistoryManager 会话丢失回归测试。"""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Dict, List, Optional

import pytest

import plugins.storage_backend.utils.history_manager as history_module
from plugins.storage_backend.utils.history_manager import HistoryManager


class _FakeSessionStore:
    """仅实现历史懒加载与延迟保存测试需要的存储接口。

    P2 修复（T16）：补齐 get_session——history_manager.save_session 的
    「None→保留现值」路径会调 get_session_by_session_id → _session_store.
    get_session()，fake 缺该方法导致 AttributeError（R1 1ef88f77 引入
    save_session 查询后未同步测试）。语义对齐真实 SessionStore：
    get_session 返回已保存的完整会话，未保存过返回 None。
    """

    is_initialized = True

    def __init__(self, sessions: List[Dict], projects: Optional[List[str]] = None):
        self.sessions = sessions
        # 项目列表（对齐真实 store.get_projects：sessions ∪ key_documents 已过滤排序）
        self._projects: List[str] = list(projects) if projects is not None else sorted(
            {s.get("project", "默认项目") for s in sessions}
        )
        self.saved_session_ids: List[str] = []
        # 已保存的完整会话记录（save_session 写入，get_session 回读）
        self._saved_sessions: Dict[str, Dict] = {}

    def get_sessions_lightweight(self, limit: int = 500) -> List[Dict]:
        return [dict(session) for session in self.sessions[:limit]]

    def get_session_count(self) -> int:
        return len(self.sessions)

    def save_session(self, session: Dict) -> bool:
        self.saved_session_ids.append(session["session_id"])
        self._saved_sessions[session["session_id"]] = session
        return True

    def get_session(self, session_id: str) -> Optional[Dict]:
        """返回已保存的完整会话；未保存过返回 None（真实 SQLite 语义）。"""
        return self._saved_sessions.get(session_id)

    def get_projects(self) -> List[str]:
        return list(self._projects)


def _make_manager(monkeypatch, tmp_path: Path) -> HistoryManager:
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(HistoryManager, "_init_storage", lambda self: None)
    return HistoryManager()


def _lightweight_session(index: int) -> Dict:
    return {
        "session_id": f"session-{index}",
        "title": f"会话 {index}",
        "project": "默认项目",
        "messages": [],
        "last_time": f"2026-07-20 12:{index % 60:02d}:00",
    }


def test_rename_keeps_published_history_snapshots_and_order(monkeypatch, tmp_path):
    manager = _make_manager(monkeypatch, tmp_path)
    manager._history_loaded = True
    manager._history_sessions = [_lightweight_session(i) for i in range(3)]
    before = [manager.get_history_list(merge_team=merge, sync_db=False) for merge in (False, True)]
    assert manager.update_session_title_by_id("session-1", "新标题")
    for merge, old in zip((False, True), before):
        rows = manager.get_history_list(merge_team=merge, sync_db=False)
        assert [row["title"] for row in rows] == ["会话 2", "新标题", "会话 0"]
        assert old[1]["title"] == "会话 1"
        assert rows[0] is old[0] and rows[2] is old[2]


def test_empty_project_queries_are_bounded_and_keep_first_duplicate(monkeypatch, tmp_path):
    manager = _make_manager(monkeypatch, tmp_path)
    manager._history_loaded = True
    newest = _lightweight_session(1)
    manager._history_sessions = [newest, dict(newest, title="旧标题"), _lightweight_session(2)]
    for i in range(200):
        assert manager.get_history_list(f"missing-{i}", sync_db=False) == []
    assert len(manager._cached_lightweight) <= 64
    assert manager._history_by_id[newest["session_id"]] is newest
    rows = manager.get_history_list(sync_db=False)
    assert [row["title"] for row in rows] == ["会话 2", "会话 1"]


def test_save_session_does_not_hide_sessions_loaded_from_sqlite(monkeypatch, tmp_path):
    """保存一条会话后，不应把已加载的第 101 条历史记录从列表中截掉。"""
    manager = _make_manager(monkeypatch, tmp_path)
    manager._history_loaded = True
    manager._history_sessions = [_lightweight_session(i) for i in range(101)]
    manager._persist_session = lambda _record: None
    original_ids = {session["session_id"] for session in manager._history_sessions}

    manager.save_session(
        [{"role": "user", "content": "更新消息", "timestamp": "2026-07-20 15:00:00"}],
        session_id="session-0",
        project="默认项目",
    )

    remaining_ids = {session["session_id"] for session in manager._history_sessions}
    assert len(remaining_ids) == 101
    assert remaining_ids == original_ids


def test_lazy_load_cannot_overwrite_a_pending_new_session(monkeypatch, tmp_path):
    """首次读取历史列表不能覆盖尚在延迟保存窗口内的新会话。"""
    manager = _make_manager(monkeypatch, tmp_path)
    store = _FakeSessionStore([_lightweight_session(1)])
    manager._use_sqlite = True
    manager._session_store = store

    # 用可控 pending 标记代替 Qt 单次定时器，稳定复现保存与首次懒加载的竞态。
    manager._persist_session = lambda record: setattr(manager, "_pending_save_session_id", record["session_id"])

    manager.save_session(
        [{"role": "user", "content": "新会话", "timestamp": "2026-07-20 15:00:00"}],
        session_id="new-session",
        project="默认项目",
    )
    manager.get_history_list()
    manager._do_save()

    assert "new-session" in {session["session_id"] for session in manager._history_sessions}
    assert store.saved_session_ids == ["new-session"]


def test_do_save_does_not_overwrite_db_with_released_empty_messages(monkeypatch, tmp_path):
    """⚠️ 回归：内存记录 messages 被置空（_release_inactive_session_messages /
    remove_session release_messages_only）后，_do_save 不得用空消息覆盖
    DB 中已有完整消息的会话。

    根因：_schedule_save 延迟保存（1000ms）与内存消息释放形成竞态——
    释放逻辑把 _history_sessions 里该会话的 messages 置为 []（保留
    preview/message_count），_do_save 到时遍历捡到空记录直接写库，
    导致历史会话 messages 被覆写为 []（DB 证据：zstd([])+preview 保留）。
    """
    manager = _make_manager(monkeypatch, tmp_path)
    store = _FakeSessionStore([_lightweight_session(1)])
    manager._use_sqlite = True
    manager._session_store = store
    manager._history_loaded = True
    manager._history_sessions = [
        {
            "session_id": "session-1",
            "title": "会话 1",
            "project": "默认项目",
            "messages": [
                {"role": "user", "content": "真实消息", "timestamp": "2026-08-18 16:00:00"},
                {"role": "assistant", "content": "真实回复", "timestamp": "2026-08-18 16:00:01"},
            ],
            "preview": "真实消息",
            "message_count": 1,
            "last_time": "2026-08-18 16:00:01",
        }
    ]

    # 模拟内存消息被释放置空（发生在 _schedule_save 的延迟窗口内）。
    # 释放路径（_release_inactive_session_messages / remove_session(
    # release_messages_only=True)）会同步打 _messages_released 标记——
    # 守卫靠它区分「内存释放，无数据可写」与「显式清空，就是要写空」。
    manager._history_sessions[0]["messages"] = []
    manager._history_sessions[0]["_messages_released"] = True
    manager._pending_save_session_id = "session-1"

    manager._do_save()

    # DB 不得收到空 messages 的覆盖写；pending 需正常清空
    assert store.saved_session_ids == []
    assert manager._pending_save_session_id is None


def test_do_save_writes_explicitly_cleared_empty_messages(monkeypatch, tmp_path):
    """🔴 /compact --clear 根因回归：显式清空的空列表**必须**落库。

    修复前：_do_save 一刀切 `not messages` 跳过 → 清空只在内存生效，
    DB 保留旧消息，任何重载（切会话/重开/重启）都把旧消息读回 =
    「清不掉」。收窄判据后只有带 _messages_released 的释放态才跳过。
    """
    manager = _make_manager(monkeypatch, tmp_path)
    store = _FakeSessionStore([_lightweight_session(1)])
    manager._use_sqlite = True
    manager._session_store = store
    manager._history_loaded = True
    manager._history_sessions = [
        {
            "session_id": "session-1",
            "title": "会话 1",
            "project": "默认项目",
            "messages": [],  # 显式清空，且**无**释放标记
            "last_time": "2026-10-11 19:40:00",
        }
    ]
    manager._pending_save_session_id = "session-1"

    manager._do_save()

    assert store.saved_session_ids == ["session-1"], "显式清空的会话必须写库（不被空守卫吞）"
    assert store._saved_sessions["session-1"]["messages"] == []


def test_import_before_first_history_load_survives_immediate_refresh(monkeypatch, tmp_path):
    """首次历史加载不能覆盖导入后尚在延迟保存窗口内的会话。"""
    manager = _make_manager(monkeypatch, tmp_path)
    store = _FakeSessionStore([_lightweight_session(1)])
    manager._use_sqlite = True
    manager._session_store = store
    manager._schedule_save = lambda session_id: setattr(manager, "_pending_save_session_id", session_id)

    imported_path = tmp_path / "imported-session.json"
    imported_path.write_text(
        json.dumps(
            {
                "session_id": "imported-session",
                "title": "导入会话",
                "project": "默认项目",
                "messages": [{"role": "user", "content": "导入内容", "timestamp": "2026-07-20 15:00:00"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    imported = manager.import_from_json(str(imported_path))
    manager.get_history_list()
    manager._do_save()

    assert imported is not None
    assert "imported-session" in {session["session_id"] for session in manager._history_sessions}
    assert store.saved_session_ids == ["imported-session"]


# ---------- pinned 字段 + 项目列表门面（历史面板置顶分组） ----------


def _mk_record(sid, project="默认项目", pinned=False, last_time="2026-09-12 00:00:00"):
    return {
        "session_id": sid,
        "title": f"会话{sid}",
        "project": project,
        "last_time": last_time,
        "saved_at": last_time,
        "message_count": 1,
        "preview": "预览",
        "messages": [{"role": "user", "content": "hi", "timestamp": last_time}],
        "pinned": pinned,
    }


def _make_manager_with_records(monkeypatch, tmp_path, records):
    manager = _make_manager(monkeypatch, tmp_path)
    manager._history_sessions = list(records)
    manager._history_loaded = True
    manager._session_store = None  # 非 SQLite 路径：不碰真实 DB
    return manager


def test_lightweight_entry_passes_pinned(monkeypatch, tmp_path):
    manager = _make_manager_with_records(monkeypatch, tmp_path, [_mk_record("a", pinned=True), _mk_record("b")])
    by_id = {s["session_id"]: s for s in manager.get_history_list(None)}
    assert by_id["a"]["pinned"] is True
    assert by_id["b"]["pinned"] is False


def test_save_session_preserves_pinned(monkeypatch, tmp_path):
    manager = _make_manager_with_records(monkeypatch, tmp_path, [_mk_record("a", pinned=True)])
    # 重新保存同一会话（不带 pinned 参数）→ 置顶状态保留
    manager.save_session(
        [{"role": "user", "content": "hi2", "timestamp": "2026-09-12 01:00:00"}],
        title="会话a",
        session_id="a",
    )
    assert manager._history_sessions[0]["pinned"] is True


def test_set_session_pinned_updates_memory(monkeypatch, tmp_path):
    manager = _make_manager_with_records(monkeypatch, tmp_path, [_mk_record("a"), _mk_record("b")])
    assert manager.set_session_pinned("a", True) is True
    assert manager.set_session_pinned("不存在", True) is False
    by_id = {s["session_id"]: s for s in manager.get_history_list(None)}
    assert by_id["a"]["pinned"] is True
    assert by_id["b"]["pinned"] is False


def test_get_project_list_distinct_sorted(monkeypatch, tmp_path):
    records = [_mk_record("a", project="zero"), _mk_record("b", project="DriFox"), _mk_record("c", project="zero")]
    manager = _make_manager_with_records(monkeypatch, tmp_path, records)
    assert manager.get_project_list() == ["DriFox", "zero"]


def test_delete_history_by_id_preserves_other_sessions_and_pending_on_failure(monkeypatch, tmp_path):
    from unittest.mock import Mock

    manager = _make_manager_with_records(monkeypatch, tmp_path, [_mk_record("a", pinned=True), _mk_record("b")])
    manager._session_store = store = Mock()
    manager._use_sqlite = True
    manager._pending_save_session_id = "a"
    store.delete_session.return_value = False
    assert not manager.delete_history_by_id("a")
    assert manager.get_pin_state("a") is True
    assert manager._pending_save_session_id == "a"

    store.delete_session.return_value = True
    assert manager.delete_history_by_id("a")
    store.delete_session.assert_called_with("a")
    assert manager._pending_save_session_id is None
    assert manager.get_pin_state("a") is None
    assert manager.get_pin_state("b") is False
    assert not list(manager.archive_dir.glob("*.json"))
    assert not list(manager.archive_dir.glob("*.jsonl.zst"))


def test_get_project_list_sqlite_includes_projects_without_sessions(monkeypatch, tmp_path):
    """SQLite 模式：仅有 key_documents 记录的空项目也必须出现在项目列表。

    回归（2026-09-13）：新建项目只写 key_documents（工作目录），首轮对话后才
    落 sessions；get_project_list 若只从会话聚合，新建项目 A 后再新建 B，
    A 失去「当前项目」兑底即从列表消失，且查重命中导致无法重建同名。
    """
    manager = _make_manager(monkeypatch, tmp_path)
    manager._history_loaded = True
    manager._history_sessions = [_mk_record("a", project="DriFox")]
    # 真实 store 口径：sessions ∪ key_documents，含无会话的空项目 zero
    manager._session_store = _FakeSessionStore([], projects=["DriFox", "zero"])
    manager._use_sqlite = True
    assert manager.get_project_list() == ["DriFox", "zero"]


# ---------- /compact --clear 显式清空落库 + 空守卫收窄（2026-10-11 根因修复） ----------


def _clearable_manager(monkeypatch, tmp_path, sid="session-1"):
    """构造一条内存记录含真实消息、且已挂 sqlite store 的 manager。"""
    manager = _make_manager(monkeypatch, tmp_path)
    manager._history_loaded = True
    manager._history_sessions = [
        {
            "session_id": sid,
            "title": "会话 1",
            "project": "默认项目",
            "messages": [
                {"role": "user", "content": "旧提问", "timestamp": "2026-10-11 19:00:00"},
                {"role": "assistant", "content": "旧回复", "timestamp": "2026-10-11 19:00:01"},
            ],
            "compaction_cache": {},
            "compaction_state": {},
            "last_time": "2026-10-11 19:00:01",
        }
    ]
    manager._session_store = _FakeSessionStore([_lightweight_session(1)])
    manager._use_sqlite = True
    return manager, manager._session_store


def test_save_cleared_session_writes_empty_messages(monkeypatch, tmp_path):
    """🔴 /compact --clear 核心回归：save_cleared_session 必须把空列表写进 store。

    修复前清空回调全程不落库；即便走延迟保存链也会被「空消息守卫」吞掉 →
    DB 保留旧消息 → 任何重载把旧消息读回 = 用户看到「清不掉」。
    """
    manager, store = _clearable_manager(monkeypatch, tmp_path)

    ok = manager.save_cleared_session("session-1", compaction_cache={"active": True, "kind": "auto_compact"})

    assert ok is True
    assert store.saved_session_ids == ["session-1"]
    saved = store._saved_sessions["session-1"]
    assert saved["messages"] == [], "清空后的空列表必须落库（不被空守卫吞）"
    assert saved["compaction_cache"]["active"] is True, "压缩缓存须随清空一并落库"
    # 内存记录同步替换为清空版，避免后续 _do_save 又把旧消息写回
    assert manager._history_sessions[0]["session_id"] == "session-1"
    assert manager._history_sessions[0]["messages"] == []


def test_save_cleared_session_invalidates_pending_save(monkeypatch, tmp_path):
    """清空需作废该会话排队中的延迟保存，否则旧快照会在清空写盘后再次写回。"""
    manager, store = _clearable_manager(monkeypatch, tmp_path)
    manager._pending_save_session_id = "session-1"
    manager._start_save_timer()
    pending = manager._save_timer
    assert pending.active

    manager.save_cleared_session("session-1")

    assert manager._pending_save_session_id is None
    assert manager._save_timer is None
    assert not pending.active

# ---------- 懒加载查询失败：不得把「查询失败」固化成「真的没有历史」（启动空列表根因） ----------

def test_lazy_load_query_failure_keeps_retryable_state(monkeypatch, tmp_path):
    """🔴 回归（2026-10-31 启动空历史）：启动瞬时 disk I/O error 时
    get_all_lightweight 静默返回 [] → _ensure_history_loaded 把空列表当真实
    数据固化 _history_loaded=True → 整个会话期历史列表为空，直到用户对话
    触发 db 签名变化才恢复。修复后：失败返回 None，加载态保持未加载可重试，
    且重试成功后必须置脏轻量缓存（失败窗口期已缓存空快照）。"""
    manager = _make_manager(monkeypatch, tmp_path)
    store = _FakeSessionStore([_lightweight_session(1), _lightweight_session(2)])
    manager._use_sqlite = True
    manager._session_store = store

    # 模拟瞬时磁盘故障：查询失败（store 层返回 None，非合法空列表）
    monkeypatch.setattr(store, "get_sessions_lightweight", lambda limit=500: None)
    result = manager.get_history_list()
    assert manager._history_loaded is False, "查询失败不得固化已加载态（否则永不重试）"
    assert result == [], "失败窗口期对外呈现空列表（不抛异常）"

    # 磁盘恢复 → 下次读取自动重试加载全量
    monkeypatch.setattr(
        store, "get_sessions_lightweight", lambda limit=500: [dict(s) for s in store.sessions[:limit]]
    )
    result = manager.get_history_list()
    assert manager._history_loaded is True, "恢复后重试应完成加载"
    assert len(result) == 2, "重试成功后 UI 读取必须拿到全量（缓存已被置脏重建）"

def test_lazy_load_success_marks_cache_dirty_for_later_readers(monkeypatch, tmp_path):
    """空快照已入缓存后，懒加载成功必须置脏缓存，否则后续读取者命中陈旧空快照。"""
    manager = _make_manager(monkeypatch, tmp_path)
    store = _FakeSessionStore([_lightweight_session(1)])
    manager._use_sqlite = True
    manager._session_store = store

    # 第一次：失败 → 空快照入缓存
    monkeypatch.setattr(store, "get_sessions_lightweight", lambda limit=500: None)
    manager.get_history_list()
    assert manager._cached_lightweight.get(None) == []

    # 第二次：成功 → 缓存必须重建而非命中空快照
    monkeypatch.setattr(store, "get_sessions_lightweight", lambda limit=500: [dict(store.sessions[0])])
    result = manager.get_history_list()
    assert len(result) == 1, "加载成功后不得再返回缓存中的空快照"

def test_reload_query_failure_keeps_memory_intact(monkeypatch, tmp_path):
    """跨进程重载查询失败（返回 None）时不得把内存历史污染成 None。"""
    manager = _make_manager(monkeypatch, tmp_path)
    store = _FakeSessionStore([_lightweight_session(1)])
    manager._use_sqlite = True
    manager._session_store = store
    manager._history_loaded = True
    manager._history_sessions = [_lightweight_session(9)]
    manager._db_signature_stored = (0.9,)
    monkeypatch.setattr(manager, "_db_signature", lambda: (1.0, 2.0))
    monkeypatch.setattr(store, "get_sessions_lightweight", lambda limit=500: None)

    manager._reload_if_db_changed()

    assert manager._history_sessions and manager._history_sessions[0]["session_id"] == "session-9", (
        "重载失败必须保留内存现有数据（不得被 None 污染）"
    )


def test_save_cleared_session_returns_false_when_session_absent(monkeypatch, tmp_path):
    """会话不在内存记录中时跳过（返回 False），不得凭空造记录。"""
    manager, store = _clearable_manager(monkeypatch, tmp_path)
    assert manager.save_cleared_session("not-there") is False
    assert store.saved_session_ids == []


def test_save_cleared_session_requires_sqlite(monkeypatch, tmp_path):
    """未启用 SQLite 时返回 False（无落库目标）。"""
    manager, _store = _clearable_manager(monkeypatch, tmp_path)
    manager._use_sqlite = False
    assert manager.save_cleared_session("session-1") is False


def test_flush_async_skips_only_released_target(monkeypatch, tmp_path):
    """flush_async 与 _do_save 同口径：只拦释放态，显式清空照写。"""
    manager, store = _clearable_manager(monkeypatch, tmp_path)

    # flush_async 把写盘丢给后台线程；测试里换成同步执行以消除竞态
    class _SyncThread:
        def __init__(self, target=None, name=None, daemon=None):
            self._target = target

        def start(self):
            if self._target:
                self._target()

    monkeypatch.setattr(history_module.threading, "Thread", _SyncThread)

    # 释放态：被打 _messages_released 标记 → 不写
    manager._history_sessions[0]["messages"] = []
    manager._history_sessions[0]["_messages_released"] = True
    manager._pending_save_session_id = "session-1"
    manager.flush_async()
    assert store.saved_session_ids == [], "释放态不得回写空列表覆盖 DB"

    # 显式清空：无标记 → 写
    del manager._history_sessions[0]["_messages_released"]
    manager._pending_save_session_id = "session-1"
    manager.flush_async()
    assert store.saved_session_ids == ["session-1"], "显式清空必须落库"


# ---------- 轻量列表缓存：多 key 交错读取不得返回陈旧列表（2026-10-15 根因） ----------


def test_cache_key_interleave_must_not_serve_stale_list(monkeypatch, tmp_path):
    """🔴 回归：缓存多 key 共用单一脏标志 → 交错读取会返回不含最新会话的旧列表。

    根因序列（真实链路：历史页 merge_team=True，欢迎卡片/工作区树 merge_team 缺省）：
      读 key1(merge_team) → 保存新会话置脏 → 读 key2 清脏 → 再读 key1 命中旧缓存。
    修复前 key1 返回保存前的快照 → 用户「历史卡片看不到刚结束的会话」。
    """
    manager = _make_manager_with_records(monkeypatch, tmp_path, [_mk_record("a"), _mk_record("b")])

    # ① 历史页先构建 merge_team 键缓存
    first = [s["session_id"] for s in manager.get_history_list("默认项目", merge_team=True)]
    assert first == ["a", "b"], first

    # ② 一轮对话结束：保存新会话（置脏）
    manager.save_session(
        [{"role": "user", "content": "新问题", "timestamp": "2026-09-12 02:00:00"}],
        title="会话c",
        session_id="c",
    )
    assert manager._cache_dirty is True

    # ③ 欢迎卡片/工作区树读取另一个键（清掉全局脏标志）
    other = [s["session_id"] for s in manager.get_history_list("默认项目")]
    assert "c" in other, other

    # ④ 用户查看历史卡片：merge_team 键必须已重建
    final = [s["session_id"] for s in manager.get_history_list("默认项目", merge_team=True)]
    assert "c" in final, f"历史卡片返回陈旧缓存：{final}"


def test_cache_key_interleave_reverse_direction(monkeypatch, tmp_path):
    """反方向交错同样必须拿到新数据（先读普通键、后读 merge_team 键）。"""
    manager = _make_manager_with_records(monkeypatch, tmp_path, [_mk_record("a")])

    # ① 欢迎卡片先构建普通键缓存
    assert [s["session_id"] for s in manager.get_history_list("默认项目")] == ["a"]

    # ② 一轮对话结束：保存新会话（置脏）
    manager.save_session(
        [{"role": "user", "content": "新问题", "timestamp": "2026-09-12 03:00:00"}],
        title="会话b",
        session_id="b",
    )

    # ③ 历史页读 merge_team 键 → 必须已包含 b
    merged = [s["session_id"] for s in manager.get_history_list("默认项目", merge_team=True)]
    assert "b" in merged, f"历史卡片返回陈旧缓存：{merged}"
    # ④ 普通键也已刷新（整表作废后重建，不再是旧快照）
    plain = [s["session_id"] for s in manager.get_history_list("默认项目")]
    assert "b" in plain, f"普通列表返回陈旧缓存：{plain}"


# ---------- 保存落盘可靠性：防抖 timer 语义、在飞写等待、失败重试 ----------


def test_save_timer_is_cancellable_instance_timer(monkeypatch, tmp_path, qapp):
    """🛡️ 回归：`QTimer.singleShot` 返回 None 曾让所有 timer 判断永假。

    旧实现 `self._save_timer = QTimer.singleShot(...)` →
    ① 合并保存请求永不生效（每次都新排定时器）；② flush/flush_async 里的
    `_save_timer is not None` 永假，取消逻辑等于没写。改为实例 QTimer 后
    必须能停掉且句柄被清空。
    """
    manager = _make_manager(monkeypatch, tmp_path)
    manager._use_sqlite = False  # 只测 timer 语义，不落盘

    manager._pending_save_session_id = "session-1"
    manager._start_save_timer()
    timer = manager._save_timer
    assert timer is not None, "定时器必须是可判活的实例对象"

    # 同一会话重复调度：合并请求，不新排定时器
    manager._schedule_save("session-1")
    assert manager._save_timer is timer, "同一会话的重复保存必须复用已有定时器"

    manager._cancel_save_timer()
    assert manager._save_timer is None
    assert not timer.active, "取消后定时器不得再触发"


def test_schedule_save_from_background_thread_does_not_wedge(monkeypatch, tmp_path, qapp):
    """后台线程调 _schedule_save 不得留下永久非 None 的 timer。

    后台 finalize 线程也会走 update_session → _schedule_save。Qt 定时器在无
    事件循环的线程不会触发；若仍写入 _save_timer，主线程后续所有调度都会被
    `if self._save_timer is not None: return` 挡掉 → 保存彻底停摆。
    """
    import threading as _threading

    manager = _make_manager(monkeypatch, tmp_path)
    manager._use_sqlite = False

    t = _threading.Thread(target=lambda: manager._schedule_save("session-1"))
    t.start()
    t.join()

    assert manager._save_timer is None, "后台线程不得留下无法触发的定时器"
    assert manager._pending_save_session_id == "session-1", "pending 仍需保留供 flush 消费"


def test_flush_waits_for_inflight_save(monkeypatch, tmp_path):
    """🛡️ 回归：flush 必须等「已交给后台但未写完」的保存结束。

    旧实现 _do_save 在起线程前就清 pending，flush() 只看 pending 判空转 →
    进程退出杀掉 daemon 写线程，最后一次保存静默丢失。
    """
    import threading as _threading
    import time as _time

    manager = _make_manager(monkeypatch, tmp_path)
    store = _FakeSessionStore([_lightweight_session(1)])
    manager._use_sqlite = True
    manager._session_store = store
    manager._history_loaded = True
    manager._history_sessions = [
        {
            "session_id": "session-1",
            "title": "会话 1",
            "project": "默认项目",
            "messages": [{"role": "user", "content": "内容", "timestamp": "2026-08-18 16:00:00"}],
        }
    ]

    gate = _threading.Event()

    def _slow_save(session):
        gate.wait(2.0)  # 模拟大会话序列化+写盘耗时
        store.saved_session_ids.append(session["session_id"])
        return True

    monkeypatch.setattr(store, "save_session", _slow_save)

    manager._pending_save_session_id = "session-1"
    manager._do_save()  # 异步：起后台线程后立即返回

    # 此刻 pending 已被清空、写线程还没写完——旧实现在这里会让 flush 空转返回
    assert manager._pending_save_session_id is None

    _threading.Timer(0.1, gate.set).start()
    manager.flush()

    assert store.saved_session_ids == ["session-1"], "flush 返回时在飞写必须已落盘"
    assert manager._save_inflight == 0


def test_background_save_failure_requeues_pending(monkeypatch, tmp_path):
    """写盘失败不得静默吞掉：重试后仍失败必须回填 pending 供后续重试。

    旧实现 except 只打 warning 就返回，而调用方已在派发前清掉 _session_dirty
    → 一次 IO 失败等于这轮内容永久不落库。
    """
    import threading as _threading

    manager = _make_manager(monkeypatch, tmp_path)
    store = _FakeSessionStore([_lightweight_session(1)])
    manager._use_sqlite = True
    manager._session_store = store
    manager._history_loaded = True
    manager._history_sessions = [
        {
            "session_id": "session-1",
            "title": "会话 1",
            "project": "默认项目",
            "messages": [{"role": "user", "content": "内容", "timestamp": "2026-08-18 16:00:00"}],
        }
    ]

    attempts = {"n": 0}

    def _always_fail(session):
        attempts["n"] += 1
        raise OSError("disk I/O error")

    monkeypatch.setattr(store, "save_session", _always_fail)

    manager._pending_save_session_id = "session-1"
    manager._do_save()
    manager._wait_inflight_saves(timeout=5.0)

    assert attempts["n"] == 3, f"失败必须重试 3 次，实际 {attempts['n']} 次"
    assert manager._pending_save_session_id == "session-1", "重试仍失败必须回填 pending"
    assert manager._save_inflight == 0, "失败路径也必须注销在飞计数"


def test_background_save_retry_succeeds_on_second_attempt(monkeypatch, tmp_path):
    """瞬时失败（第一次抛、第二次成功）不得丢保存。"""
    manager = _make_manager(monkeypatch, tmp_path)
    store = _FakeSessionStore([_lightweight_session(1)])
    manager._use_sqlite = True
    manager._session_store = store
    manager._history_loaded = True
    manager._history_sessions = [
        {
            "session_id": "session-1",
            "title": "会话 1",
            "project": "默认项目",
            "messages": [{"role": "user", "content": "内容", "timestamp": "2026-08-18 16:00:00"}],
        }
    ]

    calls = {"n": 0}

    def _flaky(session):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("temporary I/O error")
        store.saved_session_ids.append(session["session_id"])
        return True

    monkeypatch.setattr(store, "save_session", _flaky)

    manager._pending_save_session_id = "session-1"
    manager._do_save()
    manager._wait_inflight_saves(timeout=5.0)

    assert store.saved_session_ids == ["session-1"]
    assert manager._pending_save_session_id is None, "成功落盘后不得残留 pending"


def test_save_timer_actually_fires(monkeypatch, tmp_path, qapp):
    """防抖定时器必须真能触发 _do_save（实例 QTimer 的 timeout 连接要被验证）。

    只测「句柄非 None」不够：`timer.timeout.connect(self._do_save)` 若签名不匹配
    （QTimer.timeout 无参、_do_save 首参 synchronous 有默认值），连接会在运行期
    静默失败或被拒绝，保存从此不再自动发生。
    """
    from PyQt5.QtCore import QCoreApplication, QEventLoop, QTimer

    manager = _make_manager(monkeypatch, tmp_path)
    manager._use_sqlite = False  # 只验证触发，不落盘
    manager._save_delay_ms = 10

    fired = {"n": 0}
    original = manager._do_save

    def _counting(synchronous: bool = False):
        fired["n"] += 1
        return original(synchronous=synchronous)

    monkeypatch.setattr(manager, "_do_save", _counting)
    manager._pending_save_session_id = "session-1"
    manager._start_save_timer()

    loop = QEventLoop()
    QTimer.singleShot(200, loop.quit)
    loop.exec()
    QCoreApplication.processEvents()

    assert fired["n"] >= 1, "防抖定时器到期必须真正触发 _do_save"


def test_partial_tail_skips_token_estimation(monkeypatch, tmp_path):
    """partial 尾巴跳过 token 全量估算，沿用上一版 context_usage。

    流式中途落盘的半截回复每 25s 覆盖一次，为它全量遍历消息列表算 token
    是纯浪费（800 轮会话实测 0.45ms）；且该值在正常结束时会被完整消息的
    重算覆盖。跳过时必须沿用旧值，不能让占用显示在两次落盘之间清零。
    """
    manager = _make_manager(monkeypatch, tmp_path)
    manager._use_sqlite = False
    manager._history_loaded = True
    manager._history_sessions = [
        {
            "session_id": "session-1",
            "title": "会话 1",
            "project": "默认项目",
            "messages": [{"role": "user", "content": "内容", "timestamp": "2026-08-18 16:00:00"}],
            "context_usage": 12345,
        }
    ]

    manager.update_session(
        0,
        [
            {"role": "user", "content": "内容", "timestamp": "2026-08-18 16:00:00"},
            {"role": "assistant", "content": "半截回复", "_partial": True, "timestamp": "2026-08-18 16:00:01"},
        ],
    )

    record = manager._history_sessions[0]
    assert record["context_usage"] == 12345, "partial 尾巴必须沿用旧占用值，不得清零"


def test_normal_tail_still_estimates_tokens(monkeypatch, tmp_path):
    """非 partial 尾巴照常全量估算（不能因为优化而漏掉正常路径）。"""
    manager = _make_manager(monkeypatch, tmp_path)
    manager._use_sqlite = False
    manager._history_loaded = True
    manager._history_sessions = [
        {
            "session_id": "session-1",
            "title": "会话 1",
            "project": "默认项目",
            "messages": [{"role": "user", "content": "内容", "timestamp": "2026-08-18 16:00:00"}],
            "context_usage": 12345,
        }
    ]

    manager.update_session(
        0,
        [
            {"role": "user", "content": "内容", "timestamp": "2026-08-18 16:00:00"},
            {"role": "assistant", "content": "完整回复内容", "timestamp": "2026-08-18 16:00:01"},
        ],
    )

    record = manager._history_sessions[0]
    assert record["context_usage"] > 0
    assert record["context_usage"] != 12345, "正常尾巴必须重新估算，不能沿用旧值"


def test_update_session_by_id_survives_index_drift(monkeypatch, tmp_path):
    """⚠️ 回归（2026-11-27 多标签页会话污染）：按 id 更新必须抵抗下标漂移。

    HistoryManager 是全局单例，多标签页关窗时各窗口后台 finalize 线程会并发
    pop/insert `_history_sessions`。旧实现由调用方传入 index 定位记录，下标在
    并发插入后漂移 → A 会话的消息被写进 B 会话（标题保留、内容串台）。
    """
    manager = _make_manager(monkeypatch, tmp_path)
    manager._use_sqlite = False
    manager._history_loaded = True
    manager._persist_session = lambda _record: None
    manager._history_sessions = [
        {**_lightweight_session(0), "title": "目标会话"},
        {**_lightweight_session(1), "title": "旁观会话"},
    ]

    # 模拟另一窗口在本次更新前插入新会话：所有旧下标 +1
    manager.save_session(
        [{"role": "user", "content": "新会话", "timestamp": "2026-07-20 15:00:00"}],
        session_id="session-new",
        project="默认项目",
    )

    ok = manager.update_session_by_id(
        "session-0",
        [{"role": "user", "content": "目标会话的新内容", "timestamp": "2026-07-20 15:00:00"}],
    )
    assert ok

    target = manager.get_session_by_session_id("session-0")
    assert target["messages"][0]["content"] == "目标会话的新内容"
    assert target["title"] == "目标会话"
    # 旁观会话与新会话都不得被写入目标内容
    for sid in ("session-1", "session-new"):
        other = manager.get_session_by_session_id(sid)
        assert "目标会话的新内容" not in json.dumps(other["messages"], ensure_ascii=False)


def test_save_or_archive_session_uses_session_id_over_stale_cache(monkeypatch, tmp_path):
    """⚠️ 回归：会话本体 id 与调用方缓存 id 不一致时，以会话本体为准落库。"""
    from plugins.qt_frontend.widgets.ui_helpers import save_or_archive_session

    manager = _make_manager(monkeypatch, tmp_path)
    manager._use_sqlite = False
    manager._history_loaded = True
    manager._persist_session = lambda _record: None
    manager._history_sessions = [
        {**_lightweight_session(0), "title": "消石灰会话"},
        {**_lightweight_session(1), "title": "欢迎卡片会话"},
        {**_lightweight_session(2), "title": "旁观会话"},
    ]

    class _Session:
        session_id = "session-1"
        originating_project = "DriFoxPlugins"
        messages = [{"role": "user", "content": "欢迎卡片的新消息", "timestamp": "2026-07-20 15:00:00"}]

        def api_usage_dict(self):
            return {}

    # 调用方缓存停留在 session-0（旧会话），实际 session 是 session-1
    returned = save_or_archive_session(manager, _Session(), "session-0", project_fallback="默认项目")
    assert returned == "session-1"

    assert manager.get_session_by_session_id("session-0")["messages"] == []
    assert (
        manager.get_session_by_session_id("session-1")["messages"][0]["content"]
        == "欢迎卡片的新消息"
    )


def test_update_session_by_id_relocates_after_concurrent_insert(monkeypatch, tmp_path):
    """⚠️ 回归：构造记录期间列表被并发插入，替换仍须按 id 重新定位。

    旧实现先取 index、构造完直接 pop(index)/insert(0)：期间任何插入都会让
    index 指向别的会话 → 目标记录未更新，另一条会话被覆盖（标题保留、内容
    串台，2026-11-27 多标签页实机事故）。
    """
    manager = _make_manager(monkeypatch, tmp_path)
    manager._use_sqlite = False
    manager._history_loaded = True
    manager._persist_session = lambda _record: None
    manager._history_sessions = [
        {**_lightweight_session(0), "title": "目标会话"},
        {**_lightweight_session(1), "title": "旁观会话"},
    ]

    original_build = manager._build_session_record
    injected = {"done": False}

    def build_with_concurrent_insert(*args, **kwargs):
        if not injected["done"]:
            injected["done"] = True
            # 模拟另一线程在本条记录构造期间插入新会话（列表整体后移）
            manager.save_session(
                [{"role": "user", "content": "并发新会话", "timestamp": "2026-07-20 15:00:00"}],
                session_id="session-concurrent",
                project="默认项目",
            )
        return original_build(*args, **kwargs)

    monkeypatch.setattr(manager, "_build_session_record", build_with_concurrent_insert)

    ok = manager.update_session_by_id(
        "session-0",
        [{"role": "user", "content": "目标会话的新内容", "timestamp": "2026-07-20 15:00:00"}],
    )
    assert ok
    assert manager.get_session_by_session_id("session-0")["messages"][0]["content"] == "目标会话的新内容"
    # 旁观会话与并发新会话都不得被串台
    assert manager.get_session_by_session_id("session-1")["messages"] == []
    assert manager.get_session_by_session_id("session-concurrent")["messages"][0]["content"] == "并发新会话"


def test_concurrent_session_updates_do_not_cross_write(monkeypatch, tmp_path):
    """⚠️ 回归：多线程同时更新不同会话 + 插入新会话，互不串台。"""
    import threading

    manager = _make_manager(monkeypatch, tmp_path)
    manager._use_sqlite = False
    manager._history_loaded = True
    manager._persist_session = lambda _record: None
    manager._history_sessions = [
        {**_lightweight_session(0), "title": "会话A"},
        {**_lightweight_session(1), "title": "会话B"},
    ]

    def updater(sid, text):
        for i in range(60):
            manager.update_session_by_id(
                sid, [{"role": "user", "content": f"{text}{i}", "timestamp": "2026-07-20 15:00:00"}]
            )

    def inserter():
        for i in range(60):
            manager.save_session(
                [{"role": "user", "content": f"new{i}", "timestamp": "2026-07-20 15:00:00"}],
                session_id=f"new-{i}",
                project="默认项目",
            )

    threads = [
        threading.Thread(target=updater, args=("session-0", "A")),
        threading.Thread(target=updater, args=("session-1", "B")),
        threading.Thread(target=inserter),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    a = manager.get_session_by_session_id("session-0")
    b = manager.get_session_by_session_id("session-1")
    assert a["messages"][0]["content"].startswith("A")
    assert b["messages"][0]["content"].startswith("B")
    assert a["title"] == "会话A" and b["title"] == "会话B"


def test_open_from_storage_get_without_sqlite_helpers(monkeypatch, tmp_path):
    from types import SimpleNamespace

    manager = _make_manager(monkeypatch, tmp_path)
    manager._history_loaded = True
    sid = "session-0"
    full = {"session_id": sid, "messages": [{"role": "user", "content": "旧记录"}]}
    manager._session_store = SimpleNamespace(is_initialized=True, get=lambda key: full if key == sid else None)
    manager._use_sqlite = True
    for index in ([], [_lightweight_session(0)]):
        manager._history_sessions = index
        assert manager.get_session_by_session_id(sid, cache_messages=False)["messages"] == full["messages"]
        assert manager.peek_session_messages(sid) is None


def test_update_session_title_by_id_targets_session_not_shifted_index(monkeypatch, tmp_path):
    """并发插入新会话使 index 错位时，按 session_id 更新标题仍写到原会话。"""
    manager = _make_manager_with_records(monkeypatch, tmp_path, [_mk_record("a"), _mk_record("b")])
    # 模拟后台保存把新会话插到头部：原 index 0 现在指向 "new"
    manager._history_sessions.insert(0, _mk_record("new"))
    assert manager.update_session_title_by_id("b", "新标题") is True
    by_id = {s["session_id"]: s for s in manager._history_sessions}
    assert by_id["b"]["title"] == "新标题"
    assert by_id["a"]["title"] == "会话a"
    assert by_id["new"]["title"] == "会话new"
    assert manager.update_session_title_by_id("不存在", "x") is False
    # 缓存整表作废：下次 get_history_list 读到新标题
    listed = {s["session_id"]: s for s in manager.get_history_list(None)}
    assert listed["b"]["title"] == "新标题"


def test_set_user_edited_title_by_id_marks_target(monkeypatch, tmp_path):
    manager = _make_manager_with_records(monkeypatch, tmp_path, [_mk_record("a"), _mk_record("b")])
    manager._history_sessions.insert(0, _mk_record("new"))
    assert manager.set_user_edited_title_by_id("b", True) is True
    by_id = {s["session_id"]: s for s in manager._history_sessions}
    assert by_id["b"]["user_edited_title"] is True
    assert not by_id["new"].get("user_edited_title")


def test_update_session_by_id_keeps_title_updated_during_build(monkeypatch, tmp_path):
    """构建期间标题被并发更新（异步标题提交）：替换时不得用旧快照覆盖新标题。"""
    manager = _make_manager_with_records(monkeypatch, tmp_path, [_mk_record("a")])
    manager._schedule_save = lambda _sid: None
    orig_build = manager._build_session_record

    def build_and_race(*args, **kwargs):
        record = orig_build(*args, **kwargs)
        # 模拟构建期间另一线程/回调更新了标题
        manager._history_sessions[0]["title"] = "并发新标题"
        return record

    monkeypatch.setattr(manager, "_build_session_record", build_and_race)
    assert manager.update_session_by_id("a", [{"role": "user", "content": "hi2"}]) is True
    by_id = {s["session_id"]: s for s in manager._history_sessions}
    assert by_id["a"]["title"] == "并发新标题"


def test_move_to_project_by_id_targets_session_not_shifted_index(monkeypatch, tmp_path):
    """并发插入新会话使 index 错位时，按 session_id 移动项目仍移动原会话。"""
    manager = _make_manager_with_records(monkeypatch, tmp_path, [_mk_record("a"), _mk_record("b")])
    manager._history_sessions.insert(0, _mk_record("new"))
    assert manager.move_to_project_by_id("b", "项目X") is True
    by_id = {s["session_id"]: s for s in manager._history_sessions}
    assert by_id["b"]["project"] == "项目X"
    assert by_id["a"]["project"] == "默认项目"
    assert by_id["new"]["project"] == "默认项目"
    assert manager.move_to_project_by_id("不存在", "项目X") is False


def test_pin_failure_does_not_publish_uncommitted_state(monkeypatch, tmp_path):
    from types import SimpleNamespace

    manager = _make_manager_with_records(monkeypatch, tmp_path, [_mk_record("a")])
    manager._use_sqlite = True
    manager._session_store = SimpleNamespace(update_session_pinned=lambda *_: False)
    before = manager._cache_epoch
    assert not manager.set_session_pinned("a", True)
    assert not manager._history_by_id["a"].get("pinned")
    assert manager._cache_epoch == before


# 仅支持整条 save_session 的存储插件没有流式日志，手动控制写线程的执行顺序。
@pytest.fixture
def whole_record_writes(monkeypatch, tmp_path):
    manager, store = _clearable_manager(monkeypatch, tmp_path, "a")
    manager._history_sessions = [
        dict(manager._history_sessions[0], session_id=sid, messages=[{"role": "user", "content": sid}])
        for sid in ("a", "b")
    ]
    assert not manager.writes_message_log
    jobs = []

    class HeldThread:
        def __init__(self, *, target, name, daemon=None):
            self.target = target

        def start(self):
            jobs.append(self.target)

    monkeypatch.setattr(history_module, "threading", SimpleNamespace(**vars(history_module.threading)))
    monkeypatch.setattr(history_module, "time", SimpleNamespace(**vars(history_module.time)))
    monkeypatch.setattr(history_module.threading, "Thread", HeldThread)
    return manager, store, jobs


def test_independent_debounced_writes_survive_reverse_completion(whole_record_writes, monkeypatch):
    manager, store, jobs = whole_record_writes
    monkeypatch.setattr(manager, "_start_save_timer", lambda: None)
    manager._schedule_save("a")
    manager._schedule_save("b")
    manager._do_save()
    assert len(jobs) == 2
    for run in reversed(jobs):
        run()
    assert manager.flush_for_exit()
    for sid in ("a", "b"):
        saved = store.get_session(sid)
        assert saved is not None and saved["messages"][0]["content"] == sid


@pytest.mark.parametrize("first", ["_do_save", "flush_async"])
@pytest.mark.parametrize("last", ["_do_save", "flush_async", "clear", "sync"])
def test_late_write_after_reopen_or_clear(whole_record_writes, first, last):
    manager, store, jobs = whole_record_writes
    manager._pending_save_session_id = "a"
    getattr(manager, first)()
    manager._history_by_id["a"]["messages"][0]["content"] = "新问题"
    manager._pending_save_session_id = "a"
    if last == "clear":
        assert manager.save_cleared_session("a")
    elif last == "sync":
        manager._do_save(synchronous=True)
    else:
        getattr(manager, last)()
    for run in reversed(jobs):
        run()
    assert manager.flush_for_exit()
    assert store.get_session("a")["messages"] == ([] if last == "clear" else [{"role": "user", "content": "新问题"}])


@pytest.mark.parametrize("release", [False, True])
def test_two_failed_writes_can_both_be_retried_on_exit(whole_record_writes, monkeypatch, release):
    manager, store, jobs = whole_record_writes
    for sid in ("a", "b"):
        manager._pending_save_session_id = sid
        manager.flush_async()
    if release:
        manager.release_messages_except(set())
    with monkeypatch.context() as failed:
        failed.setattr(store, "save_session", lambda record: False)
        failed.setattr(history_module.time, "sleep", lambda delay: None)
        for run in jobs:
            run()
    assert manager.flush_for_exit()
    for sid in ("a", "b"):
        saved = store.get_session(sid)
        assert saved is not None and saved["messages"][0]["content"] == sid


@pytest.mark.parametrize("method", ["_do_save", "flush_async"])
def test_launch_failure_keeps_whole_record_for_exit(whole_record_writes, monkeypatch, method):
    manager, store, jobs = whole_record_writes

    def reject(thread):
        raise RuntimeError("thread unavailable")

    monkeypatch.setattr(history_module.threading.Thread, "start", reject)
    manager._pending_save_session_id = "a"
    with pytest.raises(RuntimeError, match="thread unavailable"):
        getattr(manager, method)()
    assert manager._save_inflight == 0 and not jobs
    assert manager.flush_for_exit()
    assert store.get_session("a") is not None


@pytest.mark.parametrize("method", ["_do_save", "flush_async"])
def test_worker_cannot_modify_nested_metadata_in_history(whole_record_writes, monkeypatch, method):
    manager, store, jobs = whole_record_writes
    row = manager._history_by_id["a"]
    row["metadata"] = {"tags": ["原始"]}

    def write(snapshot):
        snapshot["metadata"]["tags"].append("已归档")
        return True

    monkeypatch.setattr(store, "save_session", write)
    manager._pending_save_session_id = "a"
    getattr(manager, method)()
    jobs.pop()()
    assert row["metadata"]["tags"] == ["原始"]


@pytest.mark.parametrize("failing", [False, True])
def test_flush_accounts_for_every_failed_record(whole_record_writes, monkeypatch, failing):
    manager, store, jobs = whole_record_writes
    for sid in ("a", "b"):
        manager._pending_save_session_id = sid
        manager.flush_async()
    save = store.save_session
    with monkeypatch.context() as failed:
        failed.setattr(store, "save_session", lambda data: False)
        failed.setattr(history_module.time, "sleep", lambda delay: None)
        for run in jobs:
            run()
    if failing:
        monkeypatch.setattr(store, "save_session", lambda data: data["session_id"] != "a" and save(data))
        assert not manager.flush_for_exit()
        assert "a" in manager._failed_records
    else:
        manager.flush()
        assert store.get_session("a")
        assert not manager._failed_records
    assert store.get_session("b")


@pytest.mark.parametrize("method", ["_do_save", "flush_async"])
def test_reopen_during_queued_write_returns_latest_record(whole_record_writes, method):
    manager, store, jobs = whole_record_writes
    store.save_session({"session_id": "a", "messages": [{"role": "user", "content": "旧版本"}]})
    manager._pending_save_session_id = "a"
    getattr(manager, method)()
    manager.release_messages_except(set())
    during = manager.get_session_by_session_id("a")
    jobs.pop()()
    after = manager.get_session_by_session_id("a")
    assert during is not None and during["messages"][0]["content"] == "a"
    assert after is not None and after["messages"][0]["content"] == "a"


def test_held_whole_record_cannot_revert_rename_or_pin(whole_record_writes, monkeypatch):
    manager, store, jobs = whole_record_writes
    store.save_session({"session_id": "a", "messages": []})

    def rename(sid, title, *, manual):
        store.get_session(sid).update(title=title, user_edited_title=manual)
        return True

    def pin(sid, pinned):
        store.get_session(sid)["pinned"] = pinned
        return True

    monkeypatch.setattr(store, "rename_session", rename, raising=False)
    monkeypatch.setattr(store, "update_session_pinned", pin, raising=False)
    manager._pending_save_session_id = "a"
    manager.flush_async()
    assert manager.rename_session("a", "我改过标题")
    assert manager.set_session_pinned("a", True)
    jobs.pop()()
    saved = store.get_session("a")
    assert saved is not None
    assert saved["title"] == "我改过标题" and saved["user_edited_title"] and saved["pinned"]
    assert saved["messages"][0]["content"] == "a"


def test_whole_record_retries_before_keeping_the_clean_snapshot(whole_record_writes, monkeypatch):
    manager, store, jobs = whole_record_writes
    observed = []

    def interrupted(record):
        observed.append(record["messages"][0]["content"])
        record["messages"][0]["content"] = "不应保存"
        return False

    manager._pending_save_session_id = "a"
    manager.flush_async()
    manager.release_messages_except(set())
    with monkeypatch.context() as failed:
        failed.setattr(store, "save_session", interrupted)
        failed.setattr(history_module.time, "sleep", lambda delay: None)
        jobs.pop()()
    assert observed == ["a"] * 3
    assert manager.flush_for_exit()
    assert store.get_session("a")["messages"][0]["content"] == "a"
    assert not manager._whole_writes and manager._save_inflight == 0


def test_bad_copy_does_not_consume_the_only_pending_record(whole_record_writes):
    manager, store, jobs = whole_record_writes

    class Broken:
        def __deepcopy__(self, memo):
            raise RuntimeError("copy failed")

    manager._pending_save_session_id = "a"
    row = manager._history_by_id["a"]
    row["metadata"] = {"unavailable": Broken()}
    with pytest.raises(RuntimeError, match="copy failed"):
        manager.flush_async()
    assert manager._pending_save_session_id == "a" and not jobs
    row.pop("metadata")
    assert manager.flush_for_exit()
    assert store.get_session("a")["messages"][0]["content"] == "a"
