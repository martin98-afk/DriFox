# -*- coding: utf-8 -*-
"""SQLite 存储引擎 — 系统插件实现（id="sqlite"）。

薄包装现有 SessionRepository（行为零变化）。Phase B 扩展：实现可选能力接口
（标题/计数/输入历史），委托 SessionStore 同名方法——能力方法经 isinstance
探测（SessionTitleCapability / SessionCountsCapability / InputHistoryCapability）。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from drifox_zero.sdk import use

session_records = use("service.session_storage:session_records")


class SqliteStorageEngine:
    """SQLite 存储引擎 — 薄包装现有 SessionRepository（行为零变化）"""

    id = "sqlite"

    def __init__(self, db_dir: str = None):


        store = (
            session_records.SessionStore(db_dir=db_dir)
            if db_dir is not None
            else session_records.SessionStore.get_instance()
        )
        # 复用 SessionStore 内部已初始化的 SessionRepository，避免重复构造连接池；
        # SessionRepository 期望的是 DatabaseManager，而非 SessionStore 本身。
        self._repo = store.session_repo
        # 持有 store 引用：可选能力方法（标题/计数/输入历史）与消费方方法
        # 委托 SessionStore 同名方法，保持 get_instance() 全局单例语义
        # （db 路径/连接/线程模型不变，不产生第二个连接）。
        self._store = store

    @property
    def store(self):
        """底层 SessionStore（消费方底层访问：db 签名 / repo 构造等）"""
        return self._store

    @property
    def is_initialized(self) -> bool:
        """底层存储是否已初始化（消费方 hasattr 探测的降级判据）"""
        return self._store.is_initialized

    @property
    def _db_path(self):
        """底层 db 文件路径（history_manager 跨进程签名检查用，getattr 兼容）"""
        return getattr(self._store, "_db_path", None)

    def save(self, session: dict) -> bool:
        return self._repo.save(session)

    def get(self, session_id: str):
        return self._repo.get(session_id)

    def get_by_ids(self, session_ids: List[str]) -> Dict[str, Dict]:
        """引用会话等只需轻量正文的批量读取。"""
        return self._repo.get_by_ids(session_ids)

    def get_full_messages_by_ids(self, session_ids: list[str]) -> dict[str, list[dict]]:
        return self._store.get_full_messages_by_ids(session_ids)

    def get_all(self, limit: int = 100, offset: int = 0):
        return self._repo.get_all(limit=limit, offset=offset)

    def get_by_project(self, project: str, limit: int = 100):
        return self._repo.get_by_project(project, limit=limit)

    def get_projects(self):
        return self._repo.get_projects()

    def delete(self, session_id: str) -> bool:
        return self._repo.delete(session_id)

    def load_msg_extras(self, session_id: str, idxs: Optional[List[int]] = None) -> Dict[int, Dict]:
        """message_extras 懒读（UI 渲染 / agent_trace Thinking 回看）。"""
        return self._store.load_msg_extras(session_id, idxs)

    def prepare_branch_save(self, messages: list):
        return self._repo.prepare_branch_save(messages)

    def get_session_header(self, session_id: str) -> dict | None:
        return self._store.get_session_header(session_id)

    def read_for_archive(self, session_id: str):
        return self._repo.read_for_archive(session_id) if self._repo is not None else None

    def delete_archived_session(self, session_id: str, version: str, project: str | None = None) -> bool:
        return self._store.delete_archived_session(session_id, version, project)

    def cleanup_archived_project(self, project, versions):
        return self._store.force_cleanup_project(project, expected_ids=set(versions), archive_versions=versions)

    def get_full_session(self, session_id: str) -> dict | None:
        return self._store.get_full_session(session_id)

    def get_usage_messages(self, session_id: str) -> list[dict] | None:
        return self._store.get_usage_messages(session_id)

    def get_message_window(self, session_id: str, **kwargs) -> dict:
        return self._store.get_message_window(session_id, **kwargs)

    def search_session_content(self, query: str, **kwargs) -> list[dict] | None:
        return self._store.search_session_content(query, **kwargs)

    def session_change_token(self) -> tuple | None:
        return self._store.session_change_token()

    def get_full_messages(self, session_id: str) -> List[Dict]:
        """主 blob + extras 合并的全量消息（导出用）。"""
        return self._store.get_full_messages(session_id)

    # ---------- 消费方方法（history_manager / memory_manager / session_handler 调用集，
    # 委托 SessionStore 同名方法，行为零变化） ----------

    supports_stream_version = True

    def append_stream_part(self, session_id, field, piece, model, config, expected_version=None) -> bool:
        return self._store.append_stream_part(session_id, field, piece, model, config, expected_version)

    def replace_stream_tail(self, session_id, field, piece, model, config, tail, expected_version=None) -> bool:
        return self._store.replace_stream_tail(session_id, field, piece, model, config, tail, expected_version)

    def save_session(self, session: dict) -> bool:
        return self._store.save_session(session)

    def get_session(self, session_id: str):
        return self._store.get_session(session_id)

    def get_sessions(self, limit: int = 100, offset: int = 0):
        return self._store.get_sessions(limit=limit, offset=offset)

    def get_sessions_lightweight(self, limit: int = 100, offset: int = 0, project: str | None = None):
        return self._store.get_sessions_lightweight(limit=limit, offset=offset, project=project)

    def replace_team_snapshot(self, sid, run_id, previous, snapshot) -> bool:
        return self._store.replace_team_snapshot(sid, run_id, previous, snapshot)

    def get_sessions_by_team_run_id(self, run_id: str):
        return self._store.get_sessions_by_team_run_id(run_id)

    def get_team_first_question_candidates(self, run_id: str):
        """★★ 团队首问候选（T4 落库列查询）—— 委托底层 SessionStore。

        此前漏加此委托导致 HistoryManager._lookup_team_first_question 探测
        getter=None，70 个 run 全部走全量 fallback，启动 +325MB。
        """
        return self._store.get_team_first_question_candidates(run_id)

    def delete_session(self, session_id: str) -> bool:
        return self._store.delete_session(session_id)

    def delete_session_in_project(self, session_id: str, project: str) -> bool:
        return self._store.delete_session_in_project(session_id, project)

    def get_session_count(self) -> int:
        return self._store.get_session_count()

    def update_session_project(self, session_id: str, project: str) -> bool:
        return self._store.update_session_project(session_id, project)

    def rename_project(self, old_name: str, new_name: str, *, workspaces: list[str] | None = None) -> bool:
        return self._store.rename_project(old_name, new_name, workspaces=workspaces)

    def update_session_pinned(self, session_id: str, pinned: bool) -> bool:
        """更新会话置顶标记（历史会话置顶分组）

        此前漏加此委托 → HistoryManager.set_session_pinned 抛
        ``'SqliteStorageEngine' object has no attribute 'update_session_pinned'``，
        置顶只改内存不落库，重启即丢。
        """
        return self._store.update_session_pinned(session_id, pinned)

    def archive_sessions_by_project(self, project: str) -> int:
        return self._store.archive_sessions_by_project(project)

    def schedule_subagent_cleanup(self, days: int) -> None:
        self._store.schedule_subagent_cleanup(days)

    def clear_old_subagent_tasks(self, days: int = 7) -> int:
        return self._store.clear_old_subagent_tasks(days)

    @property
    def project_workdir(self):
        return self._store.project_workdir

    def project_records(self, project):
        return self._store.get_sessions_lightweight(limit=-1, project=project)

    def cleanup_project_snapshot(self, project, ids):
        return self._store.force_cleanup_project(project, expected_ids=set(ids))

    def force_cleanup_project(self, project_name: str) -> bool:
        return self._store.force_cleanup_project(project_name)

    def record_file_operation(
        self, session_id: str, call_id: str, tool_name: str, file_path: str, backup_path: str
    ) -> bool:
        return self._store.record_file_operation(session_id, call_id, tool_name, file_path, backup_path)

    def get_file_operations_by_call_id(self, session_id: str, call_id: str):
        return self._store.get_file_operations_by_call_id(session_id, call_id)

    def get_file_operations_for_calls(self, session_id, call_ids):
        return self._store.get_file_operations_for_calls(session_id, call_ids)

    def remove_file_backups(self, paths):
        return self._store.remove_file_backups(paths)

    def get_all_file_operations(self, session_id: str):
        return self._store.get_all_file_operations(session_id)

    def clear_session_file_operations(self, session_id: str):
        return self._store.clear_session_file_operations(session_id)

    def remove_file_operation(self, session_id: str, call_id: str) -> int:
        return self._store.remove_file_operation(session_id, call_id)

    # ---------- 可选能力：标题 / 计数 / 输入历史（委托 SessionStore 同名方法） ----------

    def rename_session(self, session_id: str, title: str, *, manual: bool) -> bool:
        return self._repo.rename_session(session_id, title, manual=manual)

    def update_session_title(self, session_id: str, title: str) -> bool:
        return self._store.update_session_title(session_id, title)

    def get_session_counts(self) -> Dict[str, int]:
        return self._store.get_session_counts()

    def get_input_history(self, limit: int = 100) -> List[Dict[str, Any]]:
        return self._store.get_input_history(limit=limit)

    def add_input_history(self, content: str, attachments: Optional[list] = None, *, session_refs=None) -> bool:
        return self._store.add_input_history(content, attachments, session_refs=session_refs)


def register(pool):
    """系统插件注册入口 — 被 runtime_component_loader.scan_roots 调用。

    source 由 loader 的 _RegistryProxy 强制为 "plugin:system"，
    本函数不显式传入，保持与 tools/providers 插件约定一致。
    """
    # 桌面宿主也会扫描随包组件，但 SQLite 引擎只能在存储所属进程构造。
    if not getattr(session_records.SessionStore, "remote", False):
        pool["storage.register"](SqliteStorageEngine())
