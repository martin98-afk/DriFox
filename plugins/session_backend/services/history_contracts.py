"""会话历史的显式读写契约。调用方只获得白名单操作。"""

from __future__ import annotations

from copy import deepcopy
from typing import Any


def history_reads(resolve):
    """延迟获取存储端口，窗口内存草稿由前端另行提供。"""

    def list_sessions(project: str | None = None, merge_team: bool = False) -> list:
        return deepcopy(list(resolve().get_history_list(project, merge_team=merge_team) or []))

    def sidebar():
        history = resolve()
        if callable(getattr(type(history), "sidebar", None)):
            return history.sidebar()
        return list_sessions(None, True), list_projects()

    def list_archived() -> list:
        return deepcopy(list(resolve().get_archived_sessions() or []))

    def list_archived_with_metadata() -> list:
        return deepcopy(list(resolve().get_archived_sessions(include_metadata=True) or []))

    def list_projects() -> list:
        return list(resolve().get_project_list() or [])

    def find_index(session_id: str) -> Any:
        return resolve().find_index_by_session_id(session_id)

    def get_session(session_id: str) -> Any:
        """按 session_id 取完整会话记录（含 messages）。"""
        row = resolve().get_session_by_session_id(session_id)
        if row and row.get("session_id") != session_id:
            return None
        return deepcopy(row)

    def get_messages(session_id: str) -> Any:
        return deepcopy(resolve().get_session_messages(session_id))

    def get_message_window(
        session_id: str,
        *,
        before_index: int | None = None,
        limit: int = 60,
        content_limit: int = 0,
        message_around_id: str = "",
    ) -> dict:
        return resolve().get_session_message_window(
            session_id,
            before_index=before_index,
            limit=limit,
            content_limit=content_limit,
            message_around_id=message_around_id,
        )

    def search_content(
        query: str,
        *,
        session_ids: list[str] | None = None,
        limit: int = 100,
        is_cancelled=None,
    ) -> list[dict]:
        return resolve().search_session_content(query, session_ids=session_ids, limit=limit, is_cancelled=is_cancelled)

    def team_sessions(run_id: str) -> list:
        return deepcopy(list(resolve().get_team_sessions_by_run_id(run_id) or []))

    return {
        "list": list_sessions,
        "page": lambda **kwargs: resolve().frontend_history_page(**kwargs),
        "project_map": lambda session_ids: resolve().frontend_project_map(session_ids),
        "sidebar": sidebar,
        "archived": list_archived,
        "archived_with_metadata": list_archived_with_metadata,
        "projects": list_projects,
        "find_index": find_index,
        "session": get_session,
        "messages": get_messages,
        "message_window": get_message_window,
        "search_content": search_content,
        "team_sessions": team_sessions,
    }


def _valid_id(sid):
    return isinstance(sid, str) and bool(sid) and sid.strip() == sid


def set_pinned(history, sid, pinned):
    return bool(_valid_id(sid) and type(pinned) is bool and history.set_session_pinned(sid, pinned))


def move(history, sid, project):
    if not _valid_id(sid) or not isinstance(project, str) or not project.strip():
        return False
    return bool(history.move_to_project_by_id(sid, project))


def open_history_v1(history, sid, hint, *, guard_archive=False):
    """后台打开快照。列表提示不得覆盖实际记录或提供旧消息和恢复票据。"""
    from .session_access import navigation_record

    result = {"version": 1, "session_id": sid, "status": "rejected"}
    if not _valid_id(sid) or hint.get("session_id") not in (None, "", sid):
        return result
    if guard_archive and history.is_archiving(sid):
        return result
    record = navigation_record(sid, mode="display", history=history)
    if record is None:
        return {**result, "status": "missing"}
    if record.get("_messages_released"):
        return result
    metadata = {k: v for k, v in hint.items() if k not in ("messages", "_open_ticket")}
    metadata.update(record)
    messages = metadata.pop("messages", None) or []
    return {
        **result, "status": "ready", "metadata": metadata, "messages": messages,
        "title": metadata.get("title") or metadata.get("name") or "历史对话",
    }


def delete_current(scope_id, sid):
    """人工确认后按原窗口重新定位会话。只使用对应连接持有的历史管理器。"""
    from .clients import by_scope
    from .session_access import is_current

    if not _valid_id(scope_id) or not _valid_id(sid):
        return False
    client = by_scope(scope_id)
    if not client or not is_current(client.backend, sid):
        return False
    backend = client.backend
    session = backend.session_manager.get_current_session()
    if not session or session.session_id != sid or session.is_temp or backend.session_removal_busy(sid):
        return False
    return bool(backend.history_manager and backend.history_manager.delete_history_by_id(sid))


def archive_one_v1(history, sid, busy, on_done):
    """单会话归档仅确认请求的 ID。存储端在派发时复核存在性和移除保护。"""
    result = {"version": 1, "session_id": sid, "status": "rejected"}
    if not _valid_id(sid) or history is None:
        return result
    if busy(sid):
        return {**result, "status": "busy"}

    def complete(ids):
        on_done([sid] if isinstance(ids, (list, tuple, set)) and sid in ids else [])

    if history.archive_session_ids_async([sid], on_done=complete):
        result["status"] = "accepted"
    return result


def archive(history, sid, on_done):
    if not _valid_id(sid) or history.find_index_by_session_id(sid) is None:
        return False
    return bool(history.archive_session_ids_async([sid], on_done=on_done))


def manual_title(history, sid, title):
    if not _valid_id(sid) or not isinstance(title, str) or not 0 < len(title.strip()) <= 512:
        return False
    return bool(history.rename_session(sid, title.strip()))


def generated_title(history, session, sid, title, *, owns, first_save=None):
    """同步兼容调用与 Worker 共用。仅在保存成功后更新内存标题。"""
    from .session_actions import rename

    if not _valid_id(sid) or getattr(session, "session_id", None) != sid or session.user_edited_title:
        return False
    if not isinstance(title, str) or not 0 < len(title.strip()) <= 50 or not owns(sid):
        return False
    title = title.strip()
    if not session.is_temp:
        if history is None:
            return False
        if first_save is not None and session.messages:
            header = getattr(history, "get_session_header", None)
            if not callable(header) or header(sid, allow_full_read=False) is None:
                saved = history.save_session(
                    session.messages,
                    title=title,
                    session_id=sid,
                    compaction_state=getattr(session, "compaction_state", {}),
                    compaction_cache=getattr(session, "compaction_cache", {}),
                    **first_save(),
                )
                if saved is False:
                    return False
        if not history.rename_session(sid, title, manual=False):
            return False
    return rename(session, title)


def archive_version(file_path):
    """只允许当前数据目录下的普通归档，确认前后比较同一文件的版本。"""
    from pathlib import Path
    from stat import S_ISREG

    from ..dependencies import base_paths

    if not isinstance(file_path, str) or not file_path.endswith((".json", ".jsonl.zst")):
        return None
    path = Path(file_path)
    root = base_paths.get_app_data_dir() / "archived"
    if path.parent != root or root.is_symlink():
        return None
    try:
        info = path.lstat()
    except OSError, ValueError:
        return None
    if not S_ISREG(info.st_mode):
        return None
    return (file_path, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def delete_archive(file_path, expected):
    from pathlib import Path

    if not expected or archive_version(file_path) != expected:
        return False
    Path(file_path).unlink()
    return True


def import_history(history, file_path):
    if not isinstance(file_path, str) or not file_path.strip():
        return None
    return history.import_from_json(file_path)


def restore_archive(history, file_path):
    version = archive_version(file_path)
    if not version:
        return None, True
    result = import_history(history, file_path)
    if not result or result.get("_keep_source"):
        return result, True
    try:
        return result, not delete_archive(file_path, version)
    except OSError:
        return result, True


def rename_legacy_archive(file_path, title):
    """原 JSON 归档改名。仅替换已读版本，不改写压缩格式。"""
    from pathlib import Path
    from tempfile import NamedTemporaryFile

    import orjson

    expected = archive_version(file_path)
    if (
        not expected
        or not file_path.endswith(".json")
        or not isinstance(title, str)
        or not 0 < len(title.strip()) <= 512
    ):
        return False
    path = Path(file_path)
    data = orjson.loads(path.read_bytes())
    if not isinstance(data, dict) or not isinstance(data.get("messages"), list):
        return False
    data["title"] = title.strip()
    stream = NamedTemporaryFile(dir=path.parent, delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            stream.write(orjson.dumps(data, option=orjson.OPT_INDENT_2))
        if archive_version(file_path) != expected:
            return False
        temporary.replace(path)
        return True
    finally:
        temporary.unlink(missing_ok=True)


def hover_summary(sid, *, activity_project, current_project, live_title, fallback_title, fixed_title):
    """Compose an activity preview strictly from the subscribed lightweight record."""
    from ..core.conversation.chat_session import is_default_title
    from ..dependencies import session_preview, shared_history

    try:
        record = shared_history().frontend_session_hover(sid) or {} if sid else {}
    except Exception:
        record = {}
    stored = str(record.get("project") or "").strip()
    project = activity_project or stored or current_project
    directory = str(record.get("worktree_path") or "").strip() if project == stored else ""
    desc = str(record.get("preview") or "").strip()
    title = fallback_title
    if sid and not fixed_title:
        for value in (live_title, record.get("title"), fallback_title):
            candidate = str(value or "").strip()
            if candidate and candidate not in ("对话", "新对话") and not is_default_title(candidate):
                title = candidate
                break
        else:
            title = desc.splitlines()[0][:64] if desc else "新对话"
        if title == desc:
            desc = ""
    trigger = str(record.get("last_user_ts") or record.get("last_time") or "")
    return {
        "project": project, "workdir": directory, "title": title, "desc": desc,
        "time": session_preview.format_relative_time(trigger) if trigger else "",
    }
