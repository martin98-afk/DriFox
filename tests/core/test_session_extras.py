# -*- coding: utf-8 -*-
"""message_extras：UI 态字段剥离 / 读回 / 兼容 测试

覆盖 specs/2026-09-07-message-extras-offload-design.md §7：
- 新库自动建 session_msg_extras 表
- save 剥离保活窗外三字段 + 主 blob 轻量化 + _x_idx 哨兵
- 保活窗内字段保留、内存事实源不被污染
- load_msg_extras 读回 / get_full_messages 合并
- 老数据（主 blob 带字段）读时兼容，首次保存收敛
- delete 级联清理 extras、compaction 重写后 extras 对齐
"""

import os

import pytest


def _fresh_store(tmp_path):
    from plugins.storage_backend.store.session_store import SessionStore

    SessionStore._instance = None
    store = SessionStore(str(tmp_path))
    assert store.is_initialized, "SessionStore 应初始化成功"
    return store


@pytest.fixture
def store(tmp_path):
    s = _fresh_store(tmp_path)
    yield s
    try:
        s.close()
    except Exception:
        pass
    from plugins.storage_backend.store.session_store import SessionStore
    from plugins.storage_backend.utils.db_manager import DatabaseManager

    SessionStore._instance = None
    DatabaseManager._instance = None


def _msg(role, content, **extra):
    m = {"role": role, "content": content, "timestamp": "2026-01-01 00:00:00"}
    m.update(extra)
    return m


def _session(session_id, messages):
    return {
        "session_id": session_id,
        "title": "t",
        "project": "默认项目",
        "messages": messages,
        "system_prompt": "",
        "compaction_state": {},
        "compaction_cache": {},
        "message_count": len(messages),
        "user_edited_title": False,
        "worktree_path": "",
        "preview": "",
        "context_usage": 0,
        "last_api_prompt_tokens": 0,
        "last_api_message_count": len(messages),
    }


def test_extras_served_from_message_log_objects(store):
    """剥离字段统一存 message_log 对象 extra，旧 session_msg_extras 表不再创建。"""
    ok, rows = store._db.execute_sql(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='session_msg_extras'"
    )
    assert ok and not rows, "旧 session_msg_extras 表不应再创建"
    messages = [_msg("assistant", f"a{i}", reasoning_content=f"t{i}") for i in range(6)]
    store.save_session(_session("s-obj", messages))
    extra = store.load_msg_extras("s-obj")
    assert extra and extra[0]["reasoning_content"] == "t0"

def test_save_offloads_fields_outside_keep_window(store):
    """保活窗外三字段剥离 + 主 blob 轻量化 + _x_idx 哨兵；内存事实源不被污染。"""
    messages = []
    for i in range(10):
        messages.append(_msg("assistant", f"a{i}", reasoning_content=f"think-{i}"))
        messages.append(_msg("tool", f"r{i}", arguments={"x": i}, diff="diff-text", name="edit", tool_call_id=f"c{i}"))
    store.save_session(_session("s1", messages))

    loaded = store.get_session("s1")
    msgs = loaded["messages"]
    first = msgs[0]
    assert "reasoning_content" not in first, "保活窗外字段应被剥离"
    assert first.get("_x_idx") == 0, "剥离消息应携带绝对索引哨兵"
    tool0 = msgs[1]
    assert "arguments" not in tool0 and "diff" not in tool0
    # 保活窗：尾部 3 条不剥离
    tail = msgs[-3:]
    for m in tail:
        assert "_x_idx" not in m, "保活窗内消息不应有哨兵"
    # 内存事实源不被污染（save 不就地修改入参）
    assert messages[0].get("reasoning_content") == "think-0"
    # 剥离字段读回验证（数据源为 message_log 对象 extra）
    extra = store.load_msg_extras("s1", [0])
    assert extra.get(0, {}).get("reasoning_content") == "think-0"


def test_keep_window_fields_retained(store):
    """保活窗内（尾部 3 条）字段原样保留在主 blob。"""
    messages = [_msg("assistant", f"a{i}", reasoning_content=f"t{i}") for i in range(6)]
    store.save_session(_session("s7", messages))
    msgs = store.get_session("s7")["messages"]
    assert "reasoning_content" in msgs[-1]
    assert "reasoning_content" in msgs[-2]
    assert "reasoning_content" in msgs[-3]
    assert "reasoning_content" not in msgs[0]


def test_compaction_rewrite_realigned(store):
    """消息变短（压缩重写）→ 全删全插让 extras 对齐新消息。"""
    messages = [_msg("assistant", f"a{i}", reasoning_content=f"t{i}") for i in range(10)]
    store.save_session(_session("s6", messages))
    assert store.load_msg_extras("s6"), "首次保存应有 extras"
    store.save_session(_session("s6", messages[:2]))
    assert store.load_msg_extras("s6") == {}, "截断后旧 extras 应被清空"


def test_repeated_save_idempotent(store):
    """重复保存内容不变时（增量指纹跳过），合并读回不重复累积。"""
    messages = [_msg("assistant", f"a{i}", reasoning_content=f"t{i}") for i in range(8)]
    s = _session("s8", messages)
    store.save_session(s)
    store.save_session(s)
    full = store.get_full_messages("s8")
    assert len(full) == 8
    assert full[0]["reasoning_content"] == "t0"


def test_get_full_messages_merges(store):
    """get_full_messages：主 blob + extras 按哨兵索引合并。"""
    messages = [_msg("tool", f"r{i}", arguments={"i": i}, name="edit", tool_call_id=f"c{i}") for i in range(6)]
    store.save_session(_session("s3", messages))
    full = store.get_full_messages("s3")
    assert len(full) == 6
    assert full[0]["arguments"] == {"i": 0}
    assert full[5]["arguments"] == {"i": 5}


def test_load_msg_extras_roundtrip_and_subset(store):
    messages = [_msg("assistant", f"a{i}", reasoning_content=f"think-{i}") for i in range(8)]
    store.save_session(_session("s2", messages))
    patch = store.load_msg_extras("s2", [0, 1])
    assert patch[0]["reasoning_content"] == "think-0"
    assert patch[1]["reasoning_content"] == "think-1"
    assert 2 not in patch
    allp = store.load_msg_extras("s2")
    assert len(allp) == 5  # 8 条 - 保活窗 3


def test_legacy_blob_fields_tolerated(store):
    """老数据：字段在主 blob → 原样读出；首次保存后窗外条目收敛进 extras。

    保活窗内尾部 3 条按设计保留字段（DeepSeek thinking 连续推理依赖），仅验证窗外条目收敛。
    """
    # 6 条消息，窗外 3 条 + 保活窗 3 条
    messages = [_msg("assistant", f"a{i}", reasoning_content=f"legacy-{i}") for i in range(6)]
    store.save_session(_session("s4", messages))
    # 手动还原旧形态：主 blob 塞回带字段版本
    from plugins.storage_backend.store.serde import serialize

    store._db.execute_sql("UPDATE sessions SET messages=? WHERE session_id='s4'", (serialize(messages),))
    loaded = store.get_session("s4")
    # 窗外条目原样读出（兼容老数据）
    assert loaded["messages"][0].get("reasoning_content") == "legacy-0"
    assert loaded["messages"][1].get("reasoning_content") == "legacy-1"
    # 首次保存收敛：窗外条目剥离到 extras，主 blob 不再带字段
    store.save_session(_session("s4", loaded["messages"]))
    msgs_after = store.get_session("s4")["messages"]
    assert "reasoning_content" not in msgs_after[0]
    assert "reasoning_content" not in msgs_after[1]
    assert "reasoning_content" not in msgs_after[2]
    # 保活窗内尾部 3 条按设计保留
    assert msgs_after[3].get("reasoning_content") == "legacy-3"
    assert msgs_after[4].get("reasoning_content") == "legacy-4"
    assert msgs_after[5].get("reasoning_content") == "legacy-5"
    # 全量读回能拿回全部 6 条 reasoning_content
    full = store.get_full_messages("s4")
    assert len(full) == 6
    assert full[0]["reasoning_content"] == "legacy-0"
    assert full[5]["reasoning_content"] == "legacy-5"


def test_load_msg_extras_empty_idxs_loads_all(store):
    """固化行为：idxs=[] 走全量分支（与 None 同义）。"""
    messages = [_msg("assistant", f"a{i}", reasoning_content=f"t{i}") for i in range(8)]
    store.save_session(_session("s10", messages))
    patch = store.load_msg_extras("s10", [])
    assert len(patch) == 5  # 8 条 - 保活窗 3


def test_load_msg_extras_out_of_range_idx(store):
    """越界 idx：无匹配行 → 空 patch，消费方按无 extras 降级。"""
    messages = [_msg("assistant", f"a{i}", reasoning_content=f"t{i}") for i in range(8)]
    store.save_session(_session("s11", messages))
    assert store.load_msg_extras("s11", [99999]) == {}


def test_load_msg_extras_unknown_session(store):
    """未保存过的 session_id：返回空 dict 而非抛错。"""
    assert store.load_msg_extras("no-such-session") == {}


def test_delete_cascades_extras(store):
    """删除会话应级联清理 session_msg_extras 子表。"""
    messages = [_msg("assistant", f"a{i}", reasoning_content=f"t{i}") for i in range(6)]
    store.save_session(_session("s5", messages))
    assert store.load_msg_extras("s5"), "前置：extras 应有数据"
    store.delete_session("s5")
    assert store.load_msg_extras("s5") == {}, "删除会话应级联清理 extras"


def test_force_cleanup_project_cascades_extras(store):
    """强制清理项目应级联清理 session_msg_extras 子表。"""
    messages = [_msg("assistant", f"a{i}", reasoning_content=f"t{i}") for i in range(6)]
    s = _session("s9", messages)
    s["project"] = "测试项目"
    store.save_session(s)
    assert store.load_msg_extras("s9"), "前置：extras 应有数据"
    store.force_cleanup_project("测试项目")
    assert store.load_msg_extras("s9") == {}, "强制清理项目应级联清理 extras"


def test_force_cleanup_project_survives_legacy_restart(tmp_path):
    """归档项目不得在重启后复活（2026-11-19 实测根因回归）

    复活链：get_projects = sessions ∪ project_workdir，归档清掉这两张表后，
    下次启动 ProjectWorkdirRepository 会把 key_documents 里 is_working_dir=1
    的行回灌进 project_workdir → 0 会话空壳项目重新出现在列表。
    force_cleanup_project 必须连 key_documents 的工作目录行一起清掉。
    """
    from plugins.storage_backend.store.project_workdir_repository import ProjectWorkdirRepository
    from plugins.storage_backend.store.session_store import SessionStore

    db_dir = str(tmp_path / "db")
    os.makedirs(db_dir, exist_ok=True)
    SessionStore._instance = None
    store = SessionStore(db_dir)
    assert store.is_initialized
    try:
        # 造老库形态：key_documents 里存着项目 P 的工作目录
        store._db.execute_sql(
            """
            CREATE TABLE IF NOT EXISTS key_documents (
                id TEXT PRIMARY KEY, project TEXT NOT NULL, file_path TEXT NOT NULL,
                file_name TEXT, added_at TEXT, added_by TEXT DEFAULT 'manual',
                is_working_dir INTEGER DEFAULT 0, UNIQUE(project, file_path)
            )
            """
        )
        store._db.execute_sql(
            "INSERT OR REPLACE INTO key_documents (id, project, file_path, is_working_dir)"
            " VALUES ('k1', 'P', '/work/p', 1)"
        )
        store._db.execute_sql(
            "INSERT OR REPLACE INTO key_documents (id, project, file_path, is_working_dir)"
            " VALUES ('k2', 'P', '/work/p/doc.md', 0)"
        )
        s = _session("sid-p", [_msg("user", "hi")])
        s["project"] = "P"
        assert store.save_session(s)
        # 项目工作目录也在（真实场景：新建项目即写 project_workdir；
        # 该表由 MemoryManager 首次读取时 ensure_table 创建）
        repo = ProjectWorkdirRepository(store._db)
        assert repo.ensure_table() is True
        assert repo.set("P", "/work/p") is True
        assert "P" in store.get_projects(), "前置：归档前项目应在列表"

        # 归档两步：删会话 + 强制清理项目
        store.delete_session("sid-p")
        assert store.force_cleanup_project("P") is True
        assert "P" not in store.get_projects(), "归档后同进程内项目应消失"

        # 重启：重建 store + 重置进程内迁移标记
        store.close()
        SessionStore._instance = None
        ProjectWorkdirRepository._legacy_synced = False
        store2 = SessionStore(db_dir)
        assert store2.is_initialized
        try:
            ProjectWorkdirRepository(store2._db).ensure_table()
            assert "P" not in store2.get_projects(), "重启后已归档项目不得复活"
        finally:
            store2.close()
    finally:
        try:
            store.close()
        except Exception:
            pass
        SessionStore._instance = None
        ProjectWorkdirRepository._legacy_synced = False


def test_force_cleanup_project_keeps_non_workdir_documents(tmp_path):
    """只清工作目录行，不动关键文档行（表还承担项目文件关联职责）"""
    from plugins.storage_backend.store.session_store import SessionStore

    db_dir = str(tmp_path / "db")
    os.makedirs(db_dir, exist_ok=True)
    SessionStore._instance = None
    store = SessionStore(db_dir)
    assert store.is_initialized
    try:
        store._db.execute_sql(
            """
            CREATE TABLE IF NOT EXISTS key_documents (
                id TEXT PRIMARY KEY, project TEXT NOT NULL, file_path TEXT NOT NULL,
                file_name TEXT, added_at TEXT, added_by TEXT DEFAULT 'manual',
                is_working_dir INTEGER DEFAULT 0, UNIQUE(project, file_path)
            )
            """
        )
        store._db.execute_sql(
            "INSERT OR REPLACE INTO key_documents (id, project, file_path, is_working_dir)"
            " VALUES ('k1', 'P', '/work/p', 1)"
        )
        store._db.execute_sql(
            "INSERT OR REPLACE INTO key_documents (id, project, file_path, is_working_dir)"
            " VALUES ('k2', 'P', '/work/p/doc.md', 0)"
        )
        store.force_cleanup_project("P")
        ok, rows = store._db.execute_sql("SELECT id, is_working_dir FROM key_documents WHERE project = 'P'")
        assert ok
        remaining = {r["id"]: r["is_working_dir"] for r in rows or []}
        assert remaining == {"k2": 0}, f"应只剩非工作目录行，实际 {remaining}"
    finally:
        try:
            store.close()
        except Exception:
            pass
        SessionStore._instance = None


def test_force_cleanup_project_without_key_documents(store):
    """极老库没有 key_documents 表：清理照常成功，不因缺表整体失败"""
    from plugins.storage_backend.store.session_store import SessionStore

    store._db.execute_sql("DROP TABLE IF EXISTS key_documents")
    s = _session("s13", [_msg("user", "hi")])
    s["project"] = "无表项目"
    assert store.save_session(s)
    assert store.force_cleanup_project("无表项目") is True, "缺 key_documents 表不应导致清理失败"
    assert store.get_session("s13") is None
    assert "无表项目" not in store.get_projects()
    SessionStore._instance = store._instance  # 保持 fixture 单一实例语义


def test_delete_session_without_extras_ok(store):
    """删除无 extras 的会话：子表 0 行受影响不影响主表删除成功。"""
    messages = [_msg("user", "hi")]
    store.save_session(_session("s12", messages))
    assert store.delete_session("s12")
    assert store.get_session("s12") is None


def test_delete_does_not_touch_other_sessions_extras(store):
    """删除 s5 不影响同库其它会话的 extras。"""
    m5 = [_msg("assistant", f"a{i}", reasoning_content=f"t{i}") for i in range(6)]
    m6 = [_msg("assistant", f"b{i}", reasoning_content=f"u{i}") for i in range(6)]
    store.save_session(_session("s5", m5))
    store.save_session(_session("s6", m6))
    store.delete_session("s5")
    assert store.load_msg_extras("s6"), "其它会话 extras 不应被误删"


def test_archive_by_project_preserves_extras(store):
    """归档（改名非删除）不清理 extras，防止后续误加级联。"""
    messages = [_msg("assistant", f"a{i}", reasoning_content=f"t{i}") for i in range(6)]
    s = _session("s13", messages)
    s["project"] = "归档项目"
    store.save_session(s)
    store.archive_sessions_by_project("归档项目")
    assert store.load_msg_extras("s13"), "归档不应清理 extras"


def test_reload_then_group_preserves_tool_args_for_render(store):
    """回归（2026-09-08 工具折叠框预览全空）：

    保存剥离 arguments 进 extras → 重进软件加载轻量 blob（带 _x_idx）→
    渲染前 group_messages_for_display → normalize_message 白名单剥掉
    _x_idx → materialize_batch_with_extras 找不到哨兵跳过补回 → 折叠框
    预览参数全空。修复后 normalize_message 必须透传 _x_idx，渲染端才能
    按 extras 补回 arguments。
    """
    from plugins.session_backend.core.conversation.message_content import group_messages_for_display
    from plugins.qt_frontend.widgets.ui_helpers import materialize_batch_with_extras

    messages = []
    for i in range(4):
        messages.append(_msg("user", f"q{i}"))
        messages.append(
            _msg(
                "tool",
                f"result-{i}",
                name="read",
                tool_call_id=f"c{i}",
                arguments={"path": f"a{i}.py", "startline": i},
                success=True,
            )
        )
    store.save_session(_session("sx", messages))

    # 模拟重进软件后的渲染数据链
    loaded = store.get_session("sx")["messages"]
    batches = group_messages_for_display(loaded)

    # 还原消息绝对索引（哨兵在 group 前的位置即 session.messages 下标）
    idx_of = {id(m): i for i, m in enumerate(loaded)}
    seen_args = []
    for b in batches:
        patched = materialize_batch_with_extras(b, "sx", store.load_msg_extras)
        for m in patched:
            if isinstance(m, dict) and m.get("role") == "tool":
                seen_args.append(m.get("arguments"))

    assert len(seen_args) == 4, f"应渲染 4 条工具消息，实际 {len(seen_args)}"
    for i, args in enumerate(seen_args):
        assert args == {"path": f"a{i}.py", "startline": i}, (
            f"第 {i} 条工具消息 arguments 补回失败（渲染后预览将为空）: {args}"
        )


@pytest.mark.parametrize("source", ["messages", "indexed", "unindexed"])
def test_reload_then_append_save_preserves_tool_args(store, source):
    """回归（2026-09-12 工具完成框描述全空且不可逆）：

    get_session_messages 返回轻量 blob（_x_idx、无 arguments）→ 加载历史
    会话后继续对话并保存 → normalize_message 给轻量消息伪造 arguments={}
    → extract_offload_fields 视为「无剥离字段」不产 extras 行 →
    _write_extras 全删旧 extras 后不插回 → 历史消息参数永久丢失。

    修复：加载路径必须返回全量消息（主 blob + extras 合并），使内存会话
    始终持有完整数据，后续保存的剥离-写回循环自洽。
    """
    from plugins.storage_backend.utils.history_manager import HistoryManager, merge_session_messages

    messages = [_msg("user", "q0")]
    for i in range(4):
        messages.append(
            _msg(
                "tool",
                f"result-{i}",
                name="grep",
                tool_call_id=f"c{i}",
                arguments={"pattern": f"p{i}"},
                success=True,
            )
        )
        messages.append(_msg("assistant", f"a{i}"))
    store.save_session(_session("sa", messages))

    assert store.load_msg_extras("sa"), "前置：保存后应有 extras"

    # 模拟加载历史会话：get_session_messages 返回轻量形态（修复前）或全量（修复后）
    hm = HistoryManager()
    hm._session_store = store
    hm._use_sqlite = True
    hm._history_sessions = store.get_sessions_lightweight() if source == "indexed" else []
    if source == "messages":
        loaded = hm.get_session_messages("sa")
    else:
        loaded = hm.get_session_by_session_id("sa", cache_messages=False)["messages"]
        assert all(not row.get("messages") for row in hm._history_sessions)
        assert loaded[0]["content"] == "q0"

    # 断言 1：加载进内存的消息必须是全量（历史 tool 消息带 arguments）
    tool_args = [m.get("arguments") for m in loaded if m.get("role") == "tool"]
    assert all(a is not None for a in tool_args), (
        f"加载后历史消息 arguments 缺失（轻量形态泄漏进内存）: {tool_args}"
    )

    # 断言 2：加载后继续对话 → 再保存 → extras 与 blob 保持完整（循环自洽）
    loaded.append(_msg("user", "继续"))
    loaded.append(_msg("assistant", "好的"))
    merged = merge_session_messages(loaded)
    store.save_session(_session("sa", merged))

    assert store.load_msg_extras("sa"), "再保存后 extras 被清空（历史参数数据丢失）"

    full = store.get_full_messages("sa")
    roundtrip = {
        m.get("tool_call_id"): m.get("arguments")
        for m in full
        if m.get("role") == "tool"
    }
    for i in range(4):
        assert roundtrip.get(f"c{i}") == {"pattern": f"p{i}"}, (
            f"call_{i} arguments 丢失: {roundtrip.get(f'c{i}')}"
        )


def test_normalize_message_does_not_fake_empty_arguments():
    """轻量剥离消息（无 arguments 键）经 normalize 后不得伪造空 dict。

    伪造的 arguments={} 会让 extract_offload_fields 误判「无剥离字段」，
    掩盖轻量消息泄漏进保存链的事实，是 2026-09-12 数据丢失链的放大器。
    """
    from plugins.session_backend.core.conversation.message_content import normalize_message

    light = {
        "role": "tool",
        "tool_call_id": "c1",
        "name": "grep",
        "content": "r",
        "_x_idx": 3,
    }
    item = normalize_message(light)
    assert item is not None
    assert "arguments" not in item, "normalize 不应为轻量消息伪造空 arguments"

    full = dict(light, arguments={"pattern": "p"})
    item2 = normalize_message(full)
    assert item2.get("arguments") == {"pattern": "p"}, "真实 arguments 必须透传"


def test_project_snapshot_includes_evicted_rows_and_rejects_membership_change(store, monkeypatch, tmp_path):
    from importlib import import_module

    from plugins.storage_backend.utils.history_manager import HistoryManager

    engine = import_module("plugins.system-storages.storages.sqlite").SqliteStorageEngine()
    monkeypatch.setattr(HistoryManager, "_init_storage", lambda self: None)
    manager = HistoryManager()
    manager._session_store = engine
    manager._use_sqlite = True
    for sid in ("a", "b", "c"):
        assert store.save_session(_session(sid, [_msg("user", sid)]))
    manager._history_limit = 1
    manager._history_sessions = store.get_sessions_lightweight(limit=1)
    manager._history_loaded = True
    assert len(manager._history_sessions) == 1
    snapshot = manager._project_records("默认项目")
    ids = {row["session_id"] for row in snapshot}
    assert ids == {"a", "b", "c"}
    evicted = next(iter(ids - {manager._history_sessions[0]["session_id"]}))
    assert manager.rename_session(evicted, "索引外会话")
    assert store.get_session_header(evicted)["title"] == "索引外会话"
    from zipfile import ZipFile

    target = tmp_path / "project.zip"
    assert manager.export_project_archive("默认项目", output_path=str(target))
    with ZipFile(target) as archive:
        assert len([name for name in archive.namelist() if name.startswith("sessions/")]) == 3
    versions = {sid: engine.read_for_archive(sid)[1] for sid in ids}
    assert store.save_session(_session("d", [_msg("user", "归档期间新增")]))
    assert manager._cleanup_archived_project("默认项目", len(ids), versions) is None
    assert {row["session_id"] for row in engine.project_records("默认项目")} == ids | {"d"}
    monkeypatch.setattr(engine, "project_records", lambda project: None)
    with pytest.raises(OSError):
        manager.delete_project("默认项目")


def test_project_cleanup_rolls_back_related_data_on_failure(store, tmp_path):
    assert store.save_session(_session("a", [_msg("user", "保留")]))
    assert store.project_workdir.set("默认项目", str(tmp_path))
    assert store.record_file_operation("a", "call", "write", "a.txt", "a.bak")
    with store._db.atomic_write() as conn:
        conn.execute(
            "CREATE TRIGGER reject_cleanup BEFORE DELETE ON sessions "
            "BEGIN SELECT RAISE(ABORT, 'simulate failure'); END"
        )
    assert not store.force_cleanup_project("默认项目", expected_ids={"a"})
    assert store.get_session_header("a")
    assert store.project_workdir.get("默认项目") == tmp_path.as_posix()
    assert store.get_file_operations_by_call_id("a", "call")


def test_project_export_uses_committed_membership_not_stale_cache(store, monkeypatch, tmp_path):
    from importlib import import_module
    from zipfile import ZipFile
    import json

    from plugins.storage_backend.utils.history_manager import HistoryManager

    engine = import_module("plugins.system-storages.storages.sqlite").SqliteStorageEngine()
    monkeypatch.setattr(HistoryManager, "_init_storage", lambda self: None)
    manager = HistoryManager()
    manager._session_store = engine
    manager._use_sqlite = True
    assert store.save_session(dict(_session("moved", [_msg("user", "其他项目正文")]), project="A"))
    assert store.save_session(dict(_session("kept", [_msg("user", "本项目正文")]), project="A"))
    manager._history_sessions = store.get_sessions_lightweight(limit=100)
    manager._history_loaded = True
    manager._refresh_db_signature()
    # 绕过旧历史缓存模拟另一写入端已提交移动。
    assert store.update_session_project("moved", "B")
    assert {row["session_id"] for row in manager._project_records("A")} == {"kept"}
    target = tmp_path / "project.zip"
    assert manager.export_project_archive("A", output_path=str(target))
    with ZipFile(target) as archive:
        members = [json.loads(archive.read(name)) for name in archive.namelist() if name.startswith("sessions/")]
        assert [record["session_id"] for record in members] == ["kept"]
        assert members[0]["messages"][0]["content"] == "本项目正文"

    original_bytes = target.read_bytes()
    read_full = manager._load_session_from_store

    def move_before_full_read(sid):
        assert store.update_session_project(sid, "B")
        return read_full(sid)

    monkeypatch.setattr(manager, "_load_session_from_store", move_before_full_read)
    assert manager.export_project_archive("A", output_path=str(target)) is None
    assert target.read_bytes() == original_bytes
    assert not list(tmp_path.glob(".*.tmp"))
    assert not manager._project_records("A")

    # 未成功提交的新会话不能静默从整组操作中漏掉，等待明确的保存结果。
    manager._failed_records["pending"] = dict(_session("pending", [_msg("user", "未提交")]), project="A")
    with pytest.raises(OSError, match="尚未提交"):
        manager._project_records("A")
    manager._failed_records.clear()


def test_partial_archive_only_deletes_current_project_members(store, monkeypatch, tmp_path):
    from importlib import import_module
    from plugins.storage_backend.utils.history_manager import HistoryManager

    engine = import_module("plugins.system-storages.storages.sqlite").SqliteStorageEngine()
    monkeypatch.setattr(HistoryManager, "_init_storage", lambda self: None)
    manager = HistoryManager()
    manager._session_store = engine
    manager._use_sqlite = True
    for sid in ("moved", "same", "failed"):
        assert store.save_session(dict(_session(sid, [_msg("user", sid)]), project="A"))
    snapshots = manager._project_records("A")
    snap = next(row for row in snapshots if row["session_id"] == "moved")
    versions = {sid: engine.read_for_archive(sid)[1] for sid in ("moved", "same")}
    assert store.update_session_project("moved", "B")
    written = []
    monkeypatch.setattr(manager, "_write_archive_file", lambda record, **kw: written.append(record) or True)
    assert not manager._write_archive_snapshot(snap, project_name="A")
    assert not written
    assert manager._cleanup_archived_project("A", 3, versions) == ["same"]
    assert store.get_session_header("moved")["project"] == "B"
    assert store.get_session_header("same") is None
    assert store.get_session_header("failed")["project"] == "A"


@pytest.mark.parametrize("change", ["message", "stream"])
@pytest.mark.parametrize("scope", ["full", "partial", "single"])
def test_archive_same_id_new_commit_is_preserved(store, monkeypatch, tmp_path, change, scope):
    """真实归档文件写完后由另一 Python 进程更新同项目同 ID，禁止删掉新正文。"""
    from importlib import import_module
    from subprocess import run
    from sys import executable

    from plugins.storage_backend.store.archive_codec import archive_paths, read_session_archive
    from plugins.storage_backend.utils.history_manager import HistoryManager

    engine = import_module("plugins.system-storages.storages.sqlite").SqliteStorageEngine()
    monkeypatch.setattr(HistoryManager, "_init_storage", lambda self: None)
    manager = HistoryManager()
    manager._session_store = engine
    manager._use_sqlite = True
    manager._history_loaded = True
    manager.archive_dir = tmp_path / "archives"
    manager.archive_dir.mkdir()
    assert store.save_session(_session("s", [_msg("user", "old")]))
    assert store.save_session(_session("unchanged", [_msg("user", "keep")]))
    snapshots = manager._archive_snapshots(manager._project_records("默认项目"))
    versions = {snap["session_id"]: manager._write_archive_snapshot(snap, project_name="默认项目") for snap in snapshots}
    assert all(versions.values())
    archive = next(path for path in archive_paths(manager.archive_dir) if path.name.endswith("_s.jsonl.zst"))
    assert [msg["content"] for msg in read_session_archive(archive)["messages"]] == ["old"]

    script = """
from pathlib import Path
import sys
from drifox_zero import configure
configure(Path.cwd())
from plugins.storage_backend.store.session_store import SessionStore
from tests.core.test_session_extras import _session, _msg
store = SessionStore(sys.argv[1])
assert store.is_initialized
if sys.argv[2] == 'message':
    assert store.save_session(_session('s', [_msg('user', 'old'), _msg('assistant', 'new committed message')]))
else:
    assert store.append_stream_part('s', 'content', 'new committed message', '', '')
store.close()
"""
    child = run([executable, "-c", script, str(store._db_dir), change], capture_output=True, text=True, timeout=20)
    assert child.returncode == 0, child.stderr
    assert [msg["content"] for msg in store.get_full_messages("s")] == ["old", "new committed message"]
    if scope == "full":
        assert manager._cleanup_archived_project("默认项目", 2, versions) is None
        assert store.get_session_header("unchanged")
    elif scope == "partial":
        assert manager._cleanup_archived_project("默认项目", 3, versions) == ["unchanged"]
        assert store.get_session_header("unchanged") is None
    else:
        assert not manager._delete_archived_version("s", versions["s"])
        assert manager._delete_archived_version("unchanged", versions["unchanged"])
    assert [msg["content"] for msg in store.get_full_messages("s")] == ["old", "new committed message"]
    assert [msg["content"] for msg in read_session_archive(archive)["messages"]] == ["old"]


def test_archive_legacy_backend_without_version_contract_fails_closed(store, monkeypatch):
    from types import SimpleNamespace
    from plugins.storage_backend.utils.history_manager import HistoryManager

    monkeypatch.setattr(HistoryManager, "_init_storage", lambda self: None)
    manager = HistoryManager()
    manager._use_sqlite = True
    deleted = []
    manager._session_store = SimpleNamespace(
        force_cleanup_project=lambda project: deleted.append(project) or True,
        delete_session=lambda sid: deleted.append(sid) or True,
    )
    assert not manager._write_archive_snapshot(_session("a", [_msg("user", "not versioned")]))
    assert manager._cleanup_archived_project("默认项目", 1, {"a": "old"}) is None
    assert manager._cleanup_archived_project("默认项目", 2, {"a": "old"}) == []
    assert not manager._delete_archived_version("a", "old") and not deleted



def test_archive_legacy_blob_preserves_full_messages_and_refuses_unmigrated_extras(store, monkeypatch, tmp_path):
    from plugins.storage_backend.store.archive_codec import archive_paths, read_session_archive
    from plugins.storage_backend.store.serde import serialize
    from plugins.storage_backend.utils.history_manager import HistoryManager

    monkeypatch.setattr(HistoryManager, "_init_storage", lambda self: None)
    manager = HistoryManager()
    manager._use_sqlite = True
    manager._session_store = store
    manager.archive_dir = tmp_path / "legacy-archives"
    manager.archive_dir.mkdir()
    msgs = [_msg("tool", f"tool{i}", arguments={"query": i}, diff="diff", name="edit", tool_call_id=f"c{i}")
            for i in range(7)]
    msgs.append(_msg("user", [{"type": "image_url", "image_url": {"url": "data:image/png;base64,original"}}]))
    assert store.save_session(_session("legacy", msgs))
    # 模拟旧版本整体消息 BLOB，工具参数与图片仍在归档内容中。
    with store._db.atomic_write() as conn:
        conn.execute("UPDATE sessions SET messages=? WHERE session_id='legacy'", (serialize(msgs),))
    snapshot = manager._write_archive_snapshot({"session_id": "legacy"})
    assert snapshot
    path = list(archive_paths(manager.archive_dir))[0]
    archived = read_session_archive(path)["messages"]
    assert [m["arguments"] for m in archived[:-1]] == [m["arguments"] for m in msgs[:-1]]
    assert archived[-1]["content"] == msgs[-1]["content"]
    # 若兼容旧写入端在快照之后产生独立 extras，必须拒绝条件删除。
    with store._db.atomic_write() as conn:
        conn.execute("CREATE TABLE session_msg_extras(session_id TEXT, data BLOB)")
        conn.execute("INSERT INTO session_msg_extras VALUES ('legacy', ?)", (b"unmigrated",))
    assert not manager._delete_archived_version("legacy", snapshot)
    assert not manager._write_archive_snapshot({"session_id": "legacy"})
    assert store.get_session_header("legacy")



def test_archive_pending_write_is_not_cancelled(store, monkeypatch):
    from plugins.storage_backend.utils.history_manager import HistoryManager

    monkeypatch.setattr(HistoryManager, "_init_storage", lambda self: None)
    manager = HistoryManager()
    manager._session_store = store
    manager._use_sqlite = True
    assert store.save_session(_session("pending", [_msg("user", "committed")]))
    manager._pending_save_session_id = "pending"
    assert manager._dispatch_archive_task([{"session_id": "pending"}]) == 0
    assert manager._pending_save_session_id == "pending"
    assert not manager._write_archive_snapshot({"session_id": "pending"})
    assert store.get_session_header("pending")
    manager._pending_save_session_id = None
