"""独立会话的创建、等待和文本读取。"""

from __future__ import annotations

import subprocess
from pathlib import Path
from threading import Event
from time import monotonic
from typing import Any
from uuid import uuid4

from app.core.conversation import events as ev
from app.core.conversation.message_content import content_to_text
from app.utils.git_worktree import GitWorktreeDetector, _run_git

_SOURCE_KEY = "delegated_from_session"
_WAIT_EVENTS = frozenset({ev.RUN_FINISHED, ev.RUN_STOPPED, ev.ERROR, ev.QUESTION_REQUESTED, ev.PERMISSION_REQUESTED})


def _create_worktree(workdir: str, session_id: str) -> str:
    root = GitWorktreeDetector.detect_git(workdir)
    if not root:
        raise ValueError("当前工作目录不属于 Git 仓库，无法创建独立工作树")
    main_root = root
    if GitWorktreeDetector.is_worktree(root):
        main_root = GitWorktreeDetector.get_main_repo_path(root)
        if not main_root or not Path(main_root).is_dir():
            raise ValueError("无法定位当前工作树的主仓库")
    path = str(Path(main_root) / ".worktrees" / f"session-{session_id}")
    try:
        result = _run_git(["worktree", "add", "-b", f"drifox/session-{session_id}", path, "HEAD"], cwd=root, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"创建工作树失败：{exc}") from exc
    if result.returncode:
        raise RuntimeError(f"创建工作树失败：{result.stderr.strip() or result.stdout.strip()}")
    GitWorktreeDetector.invalidate_worktree_caches(main_root)
    return path


def create(backend: Any, source_id: str, *, prompt: str, title: str = "", environment: str = "local") -> dict:
    prompt = str(prompt or "").strip()
    if not prompt:
        raise ValueError("首条任务不能为空")
    if environment not in {"local", "worktree"}:
        raise ValueError("environment 必须是 local 或 worktree")
    history = backend.history_manager
    if history is None:
        raise RuntimeError("会话历史不可用")

    source = backend.get_current_session(source_id)
    if source is None:
        raise RuntimeError("来源会话已关闭")
    project = backend.get_session_project(source_id)
    workdir = backend.get_session_workdir(source_id)
    session = backend.create_detached_session()
    sid = session.session_id
    worktree_path = ""
    try:
        if environment == "worktree":
            workdir = worktree_path = _create_worktree(workdir, sid)
        elif workdir and GitWorktreeDetector.is_worktree(workdir):
            worktree_path = workdir
        session.originating_project = project
        session.set_topic_summary(" ".join(str(title or "").split())[:120] or prompt.splitlines()[0][:60])
        session.set_user_edited_title()
        session.metadata.update(
            {_SOURCE_KEY: source_id, "project": project, "workdir": workdir, "worktree_path": worktree_path}
        )
        model = source.metadata.get("model")
        if isinstance(model, dict) and model.get("model_name"):
            session.metadata["model"] = dict(model)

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
        suffix = f"（工作树已创建：{worktree_path}）" if environment == "worktree" and worktree_path else ""
        raise RuntimeError(f"新会话创建失败：{exc}{suffix}") from exc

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


def _target(backend: Any, source_id: str, thread_id: str, *, messages: bool = False) -> dict:
    history = backend.history_manager
    record = backend._session_location_record(thread_id) if history is not None and thread_id else None
    if not record or (record.get("metadata") or {}).get(_SOURCE_KEY) != source_id:
        raise ValueError("未找到由本会话发起的独立会话")
    if messages:
        runner = backend._service_instance().runner_of(thread_id)
        if runner is not None:
            return {**record, "messages": list(runner.session.messages)}
        stored = history.get_session_by_session_id(thread_id, cache_messages=False)
        return {**record, "messages": list((stored or {}).get("messages") or [])}
    return record


def _state(backend: Any, thread_id: str) -> dict:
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


def read(backend: Any, source_id: str, *, thread_id: str, offset: int = 0, limit: int = 20) -> dict:
    if offset < 0 or not 1 <= limit <= 50:
        raise ValueError("offset 必须为非负数，limit 必须在 1 到 50 之间")
    record = _target(backend, source_id, thread_id, messages=True)
    # 仅返回聊天正文，工具内部输入、隐藏注入与附件原始数据仍由原会话保存。
    page = []
    for message in record["messages"]:
        role = message.get("role")
        if role not in {"user", "assistant"} or message.get("_partial") or message.get("_hook_event"):
            continue
        if content := content_to_text(message.get("content")):
            page.append({"role": role, "content": content[:8000]})
    end = offset + limit
    return {
        **_state(backend, thread_id),
        "title": record.get("title", ""),
        "messages": page[offset:end],
        "next_offset": end if end < len(page) else None,
    }


def wait(backend: Any, source_id: str, *, thread_ids: list[str], timeout: int = 10, cancelled=None) -> dict:
    if not isinstance(thread_ids, list) or not 1 <= len(thread_ids) <= 16 or not 0 <= timeout <= 10:
        raise ValueError("请传入 1 到 16 个会话 ID，等待时间范围为 0 到 10 秒")
    ids = list(dict.fromkeys(thread_ids))
    for sid in ids:
        _target(backend, source_id, sid)

    service = backend._service_instance()
    changed = Event()

    def on_event(_session_id: str, event: dict) -> None:
        if event.get("type") in _WAIT_EVENTS:
            changed.set()

    subscriptions = []
    deadline = monotonic() + timeout
    try:
        for sid in ids:
            subscriptions.append(service.subscribe(sid, on_event))
        while True:
            changed.clear()
            states = [_state(backend, sid) for sid in ids]
            ready = next((state for state in states if state["status"] not in {"running", "queued"}), None)
            if ready is not None:
                return ready
            if callable(cancelled) and cancelled():
                raise RuntimeError("等待已取消")
            remaining = deadline - monotonic()
            if remaining <= 0:
                return {"status": "timeout", "threads": states}
            changed.wait(min(remaining, 0.25) if callable(cancelled) else remaining)
    finally:
        for subscription in subscriptions:
            subscription.unsubscribe()
