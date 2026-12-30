"""宿主提供的后台会话创建、状态订阅和可见文本读取。"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

from ...dependencies import event_types as ev
from .message_content import content_to_text
from ...dependencies import git_worktree

_SOURCE_KEY = "delegated_from_session"
_STATE_EVENTS = frozenset(
    {
        ev.RUN_STARTED,
        ev.RUN_FINISHED,
        ev.RUN_STOPPED,
        ev.ERROR,
        ev.QUESTION_REQUESTED,
        ev.QUESTION_ANSWERED,
        ev.PERMISSION_REQUESTED,
        ev.PERMISSION_DECIDED,
    }
)


def _create_worktree(workdir: str, session_id: str) -> str:
    root = git_worktree.GitWorktreeDetector.detect_git(workdir)
    if not root:
        raise ValueError("当前工作目录不属于 Git 仓库，无法创建独立工作树")
    main_root = root
    if git_worktree.GitWorktreeDetector.is_worktree(root):
        main_root = git_worktree.GitWorktreeDetector.get_main_repo_path(root)
        if not main_root or not Path(main_root).is_dir():
            raise ValueError("无法定位当前工作树的主仓库")
    path = str(Path(main_root) / ".worktrees" / f"session-{session_id}")
    try:
        result = git_worktree.run_git(["worktree", "add", "-b", f"drifox/session-{session_id}", path, "HEAD"], cwd=root, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"创建工作树失败：{exc}") from exc
    if result.returncode:
        raise RuntimeError(f"创建工作树失败：{result.stderr.strip() or result.stdout.strip()}")
    git_worktree.GitWorktreeDetector.invalidate_worktree_caches(main_root)
    return path


def create(backend: Any, source_id: str, *, prompt: str, title: str, isolated_worktree: bool = False) -> dict:
    if not prompt.strip() or not title.strip():
        raise ValueError("首条任务和标题不能为空")
    session = prepare(backend, source_id, title=title, isolated_worktree=isolated_worktree)
    sid = session.session_id
    project = session.originating_project
    workdir = session.metadata["workdir"]
    request_id = uuid4().hex
    backend.submit_background_session(session, prompt, request_id)
    backend.background_session_created.emit()
    return {
        "thread_id": sid,
        "request_id": request_id,
        "title": session.topic_summary,
        "project": project,
        "workdir": workdir,
        "status": "submitted",
    }


def prepare(backend, source_id, *, title, project="", isolated_worktree=False, draft=False):
    """工具和前端共用独立会话准备过程，不切换 UI 绑定。"""
    history = backend.history_manager
    if history is None:
        raise RuntimeError("会话历史不可用")

    source = backend.get_current_session(source_id)
    if source is None:
        raise RuntimeError("来源会话已关闭")
    origin = backend.get_session_project(source_id)
    if project and project != origin and project not in history.get_project_list():
        raise ValueError("项目不存在")
    project = project or origin
    workdir = backend.get_session_workdir(source_id) if project == origin else ""
    session = backend.create_detached_session()
    sid = session.session_id
    worktree_path = ""
    try:
        if isolated_worktree:
            workdir = worktree_path = _create_worktree(workdir, sid)
        elif workdir and git_worktree.GitWorktreeDetector.is_worktree(workdir):
            worktree_path = workdir
        session.originating_project = project
        session.set_topic_summary(title)
        if title:
            session.set_user_edited_title()
        session.metadata.update(
            {_SOURCE_KEY: source_id, "project": project, "workdir": workdir, "worktree_path": worktree_path}
        )
        model = source.metadata.get("model")
        if isinstance(model, dict) and model.get("model_name"):
            session.metadata["model"] = dict(model)

        if draft:
            # 网页空草稿没有委派父子关系，也不把空记录塞进桌面历史。
            session.metadata.pop(_SOURCE_KEY)
            session.metadata["_thread_draft"] = True
            return session
        history.save_session(
            [],
            title=session.topic_summary,
            session_id=sid,
            project=project,
            worktree_path=worktree_path,
            metadata=session.metadata,
            allow_empty=True,
        )
    except Exception as exc:
        backend.forget_session(sid)
        suffix = f"（工作树已创建：{worktree_path}）" if isolated_worktree and worktree_path else ""
        raise RuntimeError(f"新会话创建失败：{exc}{suffix}") from exc
    return session


def _target(backend: Any, source_id: str, thread_id: str) -> dict:
    record = backend._session_location_record(thread_id) if backend.history_manager is not None and thread_id else None
    if not record or (record.get("metadata") or {}).get(_SOURCE_KEY) != source_id:
        raise ValueError("未找到由本会话发起的独立会话")
    return record


def status(backend: Any, source_id: str, thread_id: str) -> dict:
    _target(backend, source_id, thread_id)
    snapshot = backend.session_snapshot(thread_id)
    activity = snapshot.get("activity") or {}
    result = {"thread_id": thread_id, "seq": snapshot.get("seq", 0)}
    if snapshot.get("pending"):
        result.update(status="needs_attention", interaction=snapshot["pending"]["type"])
    elif snapshot.get("running"):
        result["status"] = "running"
    elif activity.get("state") == "error":
        result.update(status="error", error=activity.get("error", ""))
    elif snapshot.get("queued") or backend.background_session_starting(thread_id):
        result["status"] = "queued"
    else:
        result["status"] = "idle"
    return result


def messages(backend: Any, source_id: str, thread_id: str) -> dict:
    record = _target(backend, source_id, thread_id)
    runner = backend._service_instance().runner_of(thread_id)
    if runner is not None:
        history = list(runner.session.messages)
    else:
        stored = backend.history_manager.get_session_by_session_id(thread_id, cache_messages=False)
        history = (stored or {}).get("messages") or []

    # 授权只包括会话可见正文，隐藏注入、工具结果及原始附件留在宿主。
    visible = []
    for message in history:
        role = message.get("role")
        if role not in {"user", "assistant"} or message.get("_partial") or message.get("_hook_event"):
            continue
        if content := content_to_text(message.get("content")):
            visible.append({"role": role, "content": content})
    return {"title": record.get("title", ""), "messages": visible}


def subscribe(backend: Any, source_id: str, thread_id: str, notify: Callable[[], None]) -> Callable[[], None]:
    _target(backend, source_id, thread_id)

    def on_event(_session_id: str, event: dict) -> None:
        if event.get("type") in _STATE_EVENTS:
            notify()

    return backend._service_instance().subscribe(thread_id, on_event).unsubscribe
