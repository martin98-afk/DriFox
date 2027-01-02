# -*- coding: utf-8 -*-
"""会话标题提交能力 provider（host = MainWidget）。

插件只传 window_id 与标题字符串；窗口负责解析目标和刷新，后端负责校验和保存。
对齐 history_core.py：纯函数 provider，不持有窗口引用。
"""
from __future__ import annotations

from typing import Any

from loguru import logger

from ..dependencies import history_edits


def _resolve_window_by_id(window_id: str) -> Any:
    """按 _window_id 找存活聊天窗口；与 ui_core 同源，找不到返回 None。"""
    from .ui_core import _resolve_window_by_id as resolve

    return resolve(window_id)


def _session_title_commit(host: Any):
    """带全部守卫地提交标题。原 MainWidget._on_topic_summary_generated 的搬迁版。

    window_id 解析失败（窗口已关）静默返回 False，等价旧 _is_destroyed +
    RuntimeError 守卫。
    """

    def commit(window_id: str = "", title: str = "", session_id: str = "", *, defer: bool = False) -> bool:
        target = _resolve_window_by_id(window_id) if window_id else host
        if target is None:
            return False
        if not isinstance(title, str) or not isinstance(session_id, str):
            return False
        clean = title.strip()
        if not clean:
            return False

        backend = getattr(target, "backend", None)
        sid = str(session_id or "").strip()
        # The first-party generated-title caller may submit by identity without
        # synchronously reading a session or writing history on the Qt thread.
        # A True result for defer means accepted for submission, not persisted.
        if defer and sid:
            submit = getattr(backend, "commit_generated_title", None)
            if callable(submit):
                from weakref import ref

                owner = ref(target)

                def applied(ok, error=None, queued=False):
                    view = owner()
                    if error:
                        logger.warning(f"[TitleCommit] 自动标题提交失败: {error}")
                    if not ok or view is None or getattr(view, "_is_destroyed", False):
                        return
                    if str(getattr(view, "_current_session_id", "") or "") == sid:
                        session = view.session_manager.get_current_session()
                        if session is not None and session.session_id == sid and not session.user_edited_title:
                            getter = getattr(view, "_get_session_display_title", None)
                            view.title_edit.setText(getter(session) if callable(getter) else session.topic_summary)
                            view._sync_dialog_title()
                    notify = getattr(view, "_notify_history_data_changed", None)
                    if callable(notify):
                        notify()

                submit(sid, clean, applied)
                return True

        session = None
        if sid and backend is not None:
            # [统一会话] 定向到发起会话：异步生成期间用户可能已切会话，
            # 读窗口当前会话会把标题写到别的会话上
            getter = getattr(backend, "session_by_id", None)
            if callable(getter):
                session = getter(sid)
            if session is None:
                return False
        else:
            session = backend.get_current_session() if backend is not None else None
        target_sid = getattr(session, "session_id", None)
        if not target_sid or (sid and target_sid != sid):
            return False
        is_current = target_sid == getattr(target, "_current_session_id", None)

        def first_save():
            worktree_path = target._get_current_worktree_path()
            team_kwargs = {}
            if getattr(target, "_team_run_id", None):
                team_kwargs = {
                    "team_run_id": target._team_run_id,
                    "team_name": getattr(target, "_team_name", "") or "",
                    "agent_name": getattr(target, "_team_agent_name", "") or "",
                }
            resolved_project = target._resolve_session_project_fallback(
                session.session_id, target._current_project, session=session
            )
            return dict(
                project=resolved_project,
                **target._api_usage_kwargs(session),
                worktree_path=worktree_path or "",
                **team_kwargs,
            )

        initial = not sid and target._current_session_id is None
        # 已有会话交给同一 Worker 原子校验归属和手改状态。旧宿主和首次保存仍通过会话服务。
        commit_now = getattr(backend, "commit_generated_title", None)
        if not initial and callable(commit_now):
            if not commit_now(target_sid, clean, None):
                return False
        elif not history_edits(
            "history_generated_title",
            getattr(target, "history_manager", None),
            session,
            target_sid,
            clean,
            owns=getattr(backend, "owns_session", lambda requested: requested == session.session_id),
            first_save=first_save if initial else None,
        ):
            return False
        if initial and not session.is_temp and session.messages:
            target._current_session_id = target_sid
            is_current = True
        submit = getattr(getattr(target, "backend", None), "edit_session", None)
        if (initial or not callable(commit_now)) and callable(submit):
            submit(session, "rename", title=clean)

        if is_current:
            display_title = getattr(target, "_get_session_display_title", None)
            target.title_edit.setText(display_title(session) if callable(display_title) else clean)
            target._sync_dialog_title()
        # 通知历史页 / 欢迎卡 / 其他窗口刷新标题（异步生成在保存之后完成，
        # 不通知则列表停留在占位标题「对话 MM-DD HH:MM」）
        notify = getattr(target, "_notify_history_data_changed", None)
        if callable(notify):
            try:
                notify()
            except Exception as e:  # noqa: BLE001 - 通知失败不影响标题提交结果
                logger.warning(f"[TitleCommit] 历史数据变更通知失败: {e}")
        return True

    return commit


def register(registry) -> None:
    registry.register(
        "session.title.commit", _session_title_commit, surface="ui", owner="core:title"
    )
