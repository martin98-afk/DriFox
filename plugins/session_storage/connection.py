"""会话存储的进程边界。客户端只持有受限操作和版本号，存储实现留在执行端。"""

from collections.abc import Callable
from contextlib import nullcontext
from copy import deepcopy
from functools import partial
from threading import RLock

from drifox_zero.application import notification, owns_service, submit

from .bindings import operation
from .dependencies import gateway


# 白名单同时限定客户端可见操作和服务端可分派操作。禁止按任意字符串取属性。
_HISTORY_READS = frozenset(
    {
        "get_history_list",
        "frontend_history_page",
        "frontend_session_references",
        "frontend_project_map",
        "frontend_project_directory",
        "project_metadata",
        "project_root_dirs",
        "openable_project_root",
        "open_window_roots",
        "project_workspaces",
        "match_project",
        "frontend_team_restore_snapshot",
        "get_recent_lightweight",
        "get_projects",
        "get_project_list",
        "get_pin_state",
        "get_archived_sessions",
        "get_archived_session_count",
        "get_team_sessions_by_run_id",
        "get_team_first_question",
        "peek_session_record",
        "peek_session_messages",
        "get_session_header",
        "get_session_by_session_id",
        "prepare_session_open",
        "get_session_messages",
        "get_sessions_messages_bulk",
        "get_session_message_window",
        "search_session_content",
        "find_index_by_session_id",
        "get_current_title",
        "get_total_storage_size",
        "is_archiving",
        "build_export_record",
        "frontend_export_record",
    }
)
_HISTORY_COMMANDS = frozenset(
    {
        "save_session",
        "update_session_by_id",
        "save_cleared_session",
        "append_stream_part",
        "rename_session",
        "set_session_pinned",
        "move_to_project_by_id",
        "prune_team_member_snapshot",
        "delete_history_by_id",
        "rename_project",
        "bind_new_project",
        "ensure_project_root",
        "recover_project_workspace",
        "edit_project_settings",
        "replace_additional_workspace",
        "delete_project",
        "remove_project",
        "archive_session_ids_async",
        "archive_project_async",
        "archive_sessions_by_run_id_async",
        "auto_archive_scan",
        "configured_auto_archive",
        "scan_archives_async",
        "export_project_archive",
        "import_project_archive",
        "import_project_bundle",
        "export_bound_project",
        "import_from_json",
        "release_messages_except",
        "flush",
        "flush_async",
        "flush_pending_async",
    }
)
_ENGINE = frozenset(
    {
        "get",
        "get_by_ids",
        "get_all",
        "get_by_project",
        "get_projects",
        "get_session_counts",
        "get_session_count",
        "get_session",
        "get_sessions",
        "get_sessions_lightweight",
        "get_session_header",
        "get_full_session",
        "get_full_messages",
        "get_usage_messages",
        "get_message_window",
        "load_msg_extras",
        "search_session_content",
        "get_input_history",
        "add_input_history",
        "record_file_operation",
        "get_file_operations_by_call_id",
        "get_file_operations_for_calls",
        "remove_file_backups",
        "get_all_file_operations",
        "clear_session_file_operations",
        "remove_file_operation",
        "schedule_subagent_cleanup",
    }
)
_WORKDIRS = frozenset(
    {"get", "get_workspaces", "set", "set_workspaces", "clear", "delete_by_project", "list_all", "is_workdir"}
)
_PLUGIN = frozenset({"execute", "execute_immediate", "execute_batch_immediate", "ensure_schema"})

_client_only = False
_lock = RLock()
_view = None


def bind_desktop():
    global _client_only
    _client_only = True


def uses_gateway():
    global _client_only
    # 首次跨进程绑定后即使断线也不能降级为本地写入者。
    if not _client_only and not owns_service(gateway):
        _client_only = True
    return _client_only


def _request(group, name, *args, **kwargs):
    return gateway(group, name, args, kwargs)


def _allowed(group, name):
    # 端口可能比操作清单存活更久，按当前版本检查，后端分派时再复核一次。
    if group == "history":
        return name in _HISTORY_READS or name in _HISTORY_COMMANDS
    if group == "store":
        return name in _ENGINE
    if group == "workdirs":
        return name in _WORKDIRS
    return group == "plugin" and name in _PLUGIN


def _watch_history(history, notify):
    """单一订阅维护侧栏。更新只发送变化行与顺序，基线不含消息正文。"""
    previous = []

    def changes():
        rows = history.get_history_list(None, merge_team=True, sync_db=False)
        projects = history.get_project_list()
        start = 0
        while start < min(len(rows), len(previous)) and previous[start] == rows[start]:
            start += 1
        tail = 0
        while tail < min(len(rows), len(previous)) - start and previous[-1 - tail] == rows[-1 - tail]:
            tail += 1
        patch = start, len(previous) - tail, rows[start:len(rows) - tail], projects
        previous[:] = rows
        return patch

    def publish(version):
        notify(version, changes())

    version, durable = history.watch_changes(publish)
    return version, durable, changes()


def serve(group: str, name: str = "", args: tuple = (), kwargs: dict | None = None):
    if uses_gateway():
        raise ConnectionError("执行进程已断开，禁止在前端执行存储操作")
    from .services import get_session_storage

    kwargs = kwargs or {}
    if group == "history":
        history = operation("storage.history")()
        if name == "watch":
            return _watch_history(history, *args)
        if not _allowed(group, name):
            raise ValueError("未知会话存储操作")
        if name in {"archive_project_async", "delete_project", "remove_project"}:
            limit = 2 if name == "archive_project_async" else 1
            if len(args) > limit or "cleanup_project" in kwargs:
                raise PermissionError("项目清理只能由后端存储服务执行")
        if name in ("update_session_by_id", "save_session"):
            return history.save_from_frontend(name, args, kwargs)
        return getattr(history, name)(*args, **kwargs)
    if group == "store":
        if name == "flush_for_exit":
            # 前端退出只要求完成提交，正常退出标记由最后一个执行进程收尾时写入。
            return operation("storage.session_records")("SessionStore").mark_clean_shutdown(write_marker=False)
        if name == "ready":
            return operation("storage.store")().is_initialized
        if name == "usage":
            from datetime import date

            today, days = args
            load = operation("storage.token_usage_stats")("load_daily_usage")
            return load(
                today=date.fromisoformat(today) if today else None, **({"days": days} if days is not None else {})
            )
        if name == "legacy_tasks":
            return operation("storage.store")().legacy_tasks()
        if _allowed(group, name):
            storage = get_session_storage()
            if name == "schedule_subagent_cleanup" and not callable(getattr(storage, name, None)):
                # 老存储插件只有同步清理接口，仍在存储所属进程内调用。
                storage.clear_old_subagent_tasks(*args, **kwargs)
                return None
            return getattr(storage, name)(*args, **kwargs)
    if group == "workdirs" and _allowed(group, name):
        workdirs = getattr(get_session_storage(), "project_workdir", None)
        if workdirs is None:
            raise RuntimeError("当前存储引擎不支持项目工作目录")
        return getattr(workdirs, name)(*args, **kwargs)
    if group == "plugin" and _allowed(group, name):
        from .capabilities.db_guard import PluginDBProxy

        operation("storage.store")()
        plugin, *values = args
        return getattr(PluginDBProxy(plugin), name)(*values, **kwargs)
    raise ValueError("未知会话存储操作")


class _Port:
    def __init__(self, group):
        self.group = group

    def __getattr__(self, name: str) -> Callable:
        if not _allowed(self.group, name):
            raise AttributeError(name)
        return partial(_request, self.group, name)


class _EngineView(_Port):
    project_workdir = _Port("workdirs")

    def get_input_history_async(self, done):
        def settled(reply):
            try:
                history = reply.result()
            except Exception as error:
                done(None, error)
            else:
                done(history, None)

        return submit(gateway, settled, "store", "get_input_history", (), {})

    def schedule_subagent_cleanup_async(self, days):
        def settled(reply):
            try:
                reply.result()
            except Exception:
                from loguru import logger

                logger.exception("后台子智能体日志清理提交失败")

        submit(gateway, settled, "store", "schedule_subagent_cleanup", (days,), {})

    @property
    def history(self):
        return history()

    @property
    def is_initialized(self):
        return _request("store", "ready")


engine = _EngineView("store")


class _HistoryView(_Port):
    # 单一进程连接只订阅一次。Qt 窗口通过弱订阅收到变化提示，最新内容始终向后端查询。
    def __init__(self):
        super().__init__("history")
        self.revision = -1
        self.listeners = []
        self._rows = []
        self._projects = []
        version, self.writes_message_log, initial = _request("history", "watch", notification(self._changed))
        self._changed(version, initial)

    def sidebar(self):
        return deepcopy(self._rows), list(self._projects)

    def _sidebar_member(self, session_id):
        """团队汇总行不是会话自身投影。只读推送索引，不做额外 RPC。"""
        for group in self._rows:
            rows = (group.get("members") or ()) if group.get("team_merged") else (group,)
            for row in rows:
                if row.get("session_id") == session_id:
                    return row
        return None

    def frontend_session_hover(self, session_id):
        """悬停只显示后端已推送的轻量投影，缺项不阻塞 UI 查询。"""
        row = self._sidebar_member(session_id)
        if row is None:
            return {}
        return {
            key: row.get(key) or ""
            for key in ("session_id", "title", "project", "worktree_path", "preview", "last_user_ts", "last_time")
        }

    def navigation_revision(self, session_id):
        """只读侧栏投影；缺失不代表不存在，索引外历史仍由后台打开。"""
        row = self._sidebar_member(session_id)
        if row is not None:
            return tuple(row.get(key) for key in ("last_time", "message_count", "title", "project"))
        return None

    def subscribe(self, callback):
        from weakref import WeakMethod

        self.listeners.append(WeakMethod(callback))

    def _changed(self, version, patch):
        if version <= self.revision:
            return
        start, stop, records, projects = patch
        self._rows[start:stop] = records
        self._projects = projects
        self.revision = version
        self.listeners = [ref for ref in self.listeners if ref() is not None]
        for ref in self.listeners:
            if callback := ref():
                try:
                    callback()
                except Exception:
                    from loguru import logger

                    logger.exception("历史变更通知失败")

    def flush_async(self):
        """后端捕获待写副本，不要求 Qt 等待接单。退出时仍使用同步 flush。"""

        def settled(reply):
            try:
                reply.result()
            except Exception:
                from loguru import logger

                logger.exception("后台历史提交失败")

        # 异步与同步调用共享有序发送队列，后续存储请求不能越过本次提交。
        submit(gateway, settled, "history", "flush_async", (), {})

    def prepare_branch_save(self, messages):
        # 编码器的线程本地预热上下文不能跨进程，实际保存仍由后端完整编码。
        return nullcontext()

    def __getattr__(self, name: str) -> Callable:
        invoke = super().__getattr__(name)
        if name not in {
            "archive_project_async",
            "archive_session_ids_async",
            "archive_sessions_by_run_id_async",
            "auto_archive_scan",
            "configured_auto_archive",
            "scan_archives_async",
            "delete_project",
        }:
            return invoke

        def submit(*args, **kwargs):
            for key, value in kwargs.items():
                if key in {"on_done", "callback"} and value is not None:
                    kwargs[key] = notification(value)
            return invoke(*(notification(v) if callable(v) else v for v in args), **kwargs)

        return submit


def history():
    global _view
    if not uses_gateway():
        return operation("storage.history")()
    with _lock:
        if _view is None:
            _view = _HistoryView()
        return _view


def import_project_url(url):
    """Local confirmed URL flow. No URL dispatch on the worker gateway or client-supplied cleanup path."""
    if not isinstance(url, str) or not url.strip():
        raise ValueError("缺少项目链接")
    download = operation("storage.project_transfer")("downloaded_archive")
    with download(url) as archive:
        return history().import_project_bundle(archive)


def require_local():
    if uses_gateway():
        raise PermissionError("会话数据库只能在存储所属进程打开")


def prepare():
    return store().is_initialized


def finish():
    if uses_gateway():
        return _request("store", "flush_for_exit")
    return operation("storage.session_records")("SessionStore").mark_clean_shutdown()


def store():
    return engine if uses_gateway() else operation("storage.store")()


class _Records:
    remote = True

    @staticmethod
    def get_instance():
        return engine


def session_records(member):
    if uses_gateway() and member == "SessionStore":
        return _Records
    return operation("storage.session_records")(member)


def legacy_tasks():
    return _request("store", "legacy_tasks")


def token_usage_stats(member):
    if uses_gateway() and member == "load_daily_usage":
        return lambda today=None, days=None: _request("store", "usage", today.isoformat() if today else None, days)
    return operation("storage.token_usage_stats")(member)
