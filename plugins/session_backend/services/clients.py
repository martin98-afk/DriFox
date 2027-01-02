"""嵌入式前端的本地会话连接。

只接受已声明的命令、状态和事件。调用方保存不透明的连接 ID，不能取出引擎、
执行器或 worker。需要跨进程传输时使用 session.command / state / events。
"""

from __future__ import annotations

from contextlib import ExitStack
from copy import deepcopy
from functools import partial
from uuid import uuid4

from ..core.conversation.backend import ChatBackend, _put_hook_message
from ..core.conversation.service import ConversationService
from . import execution_queries
from ..dependencies import selection_api
from . import session_access
ModelSelection = selection_api.ModelSelection

_COMMANDS = {
    "remember_directory": execution_queries.remember_directory,
    "select_runtime": execution_queries.select_runtime,
    "set_tool_permission_controller": ChatBackend.set_tool_permission_controller,
    "apply_agent_permissions": ChatBackend.apply_agent_permissions,
    "refresh_management_session": ChatBackend.refresh_management_session,
    "ensure_deferred_components": ChatBackend.ensure_deferred_components,
    "create_session": ChatBackend.create_session,
    "create_detached_session": ChatBackend.create_detached_session,
    "register_owned_session": ChatBackend.register_owned_session,
    "retry_team_delivery": ChatBackend.retry_team_delivery,
    "trigger_session_start_hook": ChatBackend.trigger_session_start_hook,
    "trigger_session_event": ChatBackend.trigger_session_event,
    "forget_session": ChatBackend.forget_session,
    "set_current_session": ChatBackend.set_current_session,
    "switch_session": ChatBackend.switch_session,
    "set_session_context": ChatBackend.set_session_context,
    "reset_project_context_dedup": ChatBackend.reset_project_context_dedup,
    "send_to_session": ChatBackend.send_to_session,
    "edit_queued": ChatBackend.edit_queued,
    "send_message_to_engine": ChatBackend.send_message_to_engine,
    "deliver_internal_message": ChatBackend.deliver_internal_message,
    "save_messages_to_session": ChatBackend.save_messages_to_session,
    "forget_internal_delivery": ChatBackend.forget_internal_delivery,
    "switch_agent": ChatBackend.switch_agent,
    "set_current_agent": ChatBackend.set_current_agent,
    "stop_streaming": ChatBackend.stop_streaming,
    "cancel_streaming": ChatBackend.cancel_streaming,
    "cleanup_worker": ChatBackend.cleanup_worker,
    "provide_question_answer": ChatBackend.provide_question_answer,
    "approve_tool_permission": ChatBackend.approve_tool_permission,
    "decide_tool_permission": ChatBackend.decide_tool_permission,
    "deny_tool_permission": ChatBackend.deny_tool_permission,
    "execute_skill": ChatBackend.execute_skill,
    "withdraw_interject": ChatBackend.withdraw_interject,
    "reclaim_pending_interjects": ChatBackend.reclaim_pending_interjects,
    "take_recovered_interjects": ChatBackend.take_recovered_interjects,
    "prepare_memory": ChatBackend._deferred_create_memory_manager,
    "prepare_tools": ChatBackend._deferred_create_tool_resources,
    "prepare_engines": ChatBackend._deferred_create_engines,
    "warm_git": ChatBackend._deferred_warm_git_cache,
    "warm_lsp": ChatBackend._prewarm_lsp_imports,
}
_READS = {
    "member_options": execution_queries.member_options,
    "task_roles": execution_queries.task_roles,
    "spawn_roles": execution_queries.spawn_roles,
    "agents_ready": lambda backend: backend.agent_manager is not None,
    "workspace_extras": execution_queries.workspace_extras,
    "project_directory": execution_queries.project_directory,
    "active_allowed": session_access.active_allowed,
    "lifecycle_status": session_access.lifecycle_status,
    "owns_session": ChatBackend.owns_session,
    "get_current_session": ChatBackend.get_current_session,
    "get_primary_agents": ChatBackend.get_primary_agents,
    "get_agent": ChatBackend.get_agent,
    "session_snapshot": ChatBackend.session_snapshot,
    "approval_state": ChatBackend.approval_state,
    "session_removal_busy": ChatBackend.session_removal_busy,
    "get_session_project": ChatBackend.get_session_project,
    "get_session_workdir": ChatBackend.get_session_workdir,
    "get_context_usage_snapshot": ChatBackend.get_context_usage_snapshot,
    "get_last_cache_stats": ChatBackend.get_last_cache_stats,
    "resolve_session_for_runner": ChatBackend.resolve_session_for_runner,
    "session_by_id": ChatBackend._session_by_id,
    "is_session_pinned": ChatBackend._is_session_pinned,
    "internal_delivery_is_busy": ChatBackend._internal_delivery_is_busy,
}
_NOTICES = frozenset({
    "ui_session_event",
    "session_run_finished",
    "background_session_created",
    "service_question_event",
    "session_created",
    "session_changed",
    "session_event",
    "session_deleted",
    "messages_updated",
    "model_input_captured",
    "stream_started",
    "stream_chunk",
    "stream_finished",
    "reasoning_content",
    "tool_call_started",
    "tool_result_received",
    "background_tool_result",
    "permission_requested",
    "error_occurred",
    "conversation_error",
    "context_updated",
    "tool_resources_ready",
    "hook_status_changed",
})
_clients = {}


def set_session_model(backend, sid, config_id, model, provider):
    """写入所持会话，返回是否同步前台选择。过期请求不得重建其他客户端的会话。"""
    if not backend.owns_session(sid):
        return None
    session = backend._session_by_id(sid)
    if session is None and backend.ensure_session_runner(sid):
        session = backend._session_by_id(sid)
    if session is None:
        return None
    if not isinstance(session.metadata, dict):
        session.metadata = {}
    session.metadata["model"] = {"config_id": config_id, "model_name": model, "provider_name": provider}
    return backend.get_current_session() is session


def _interrupted_reply(messages, turn_id):
    """返回本轮助手消息的下标。必须在合并前核对快照，以免旧问题混入新会话。"""
    from ..core.conversation.message_content import _is_hook_message, user_turn_id

    replies = []
    for index in range(len(messages) - 1, -1, -1):
        msg = messages[index]
        if msg.get("role") == "assistant":
            replies.append(index)
        elif msg.get("role") == "user" and not msg.get("_interject_pending"):
            if turn_id and turn_id in (user_turn_id(msg), msg.get("_delivery_id")):
                return replies
            if not _is_hook_message(msg):
                break
    return None if turn_id else replies


def _closing_stop(backend, closing):
    """关窗后只能使用本轮的权威快照。新保存、截断和删除都会作废票据。"""
    from copy import copy

    from ..core.conversation.message_merge import merge_worker_messages

    sid = closing.get("session_id")
    history = backend.history_manager
    if not sid or history is None or history.writes_message_log or not backend.owns_session(sid):
        return None
    current = backend.get_current_session()
    if current is None or current.is_temp or current.session_id != sid or backend._ui_session_id not in ("", sid):
        return None
    # 只留本轮数据，不保留客户端、窗口或其 RPC 回调。
    session = copy(current)
    ticket = history.reserve_snapshot(sid)

    def save(interrupted):
        def write():
            replies = _interrupted_reply(interrupted or session.messages, closing.get("turn_id"))
            if replies is None:
                return
            # 先按原文匹配身份，再补元数据。并发插话只追加在 worker 的消息后面。
            messages = merge_worker_messages(interrupted, session.messages) if interrupted else list(session.messages)
            if (elapsed := closing.get("elapsed")) is not None:
                for index in replies:
                    msg = messages[index] = dict(messages[index])
                    if index == replies[0] or "elapsed" not in msg:
                        msg["elapsed"] = round(elapsed, 1)
                    if not msg.get("config_id") and closing.get("config_id"):
                        msg["config_id"] = closing["config_id"]
            if interrupted:
                session.set_messages(messages)
                messages = session.messages
            # 关窗已保存首份快照。仅更新原记录，保留目录、项目和标题，绝不重新创建。
            history.update_session_by_id(
                sid,
                messages,
                compaction_state=session.compaction_state,
                compaction_cache=session.compaction_cache,
                **session.api_usage_dict(),
            )

        # 首份快照已在关窗时异步派发。不能在历史锁内等待它完成。
        history.flush()
        if history.commit_snapshot(sid, ticket, write):
            history.flush()

    return save


def _activation_workspace(backend, record, hint, *, previous_temp=False):
    """在执行端解析项目目录。会话工作树不修改全局项目根。"""
    import os
    from pathlib import Path

    from ..dependencies import base_paths, base_settings, git_worktree

    project = record.get("project") or "默认项目"
    detector = git_worktree.GitWorktreeDetector
    tree = str(record.get("worktree_path") or (record.get("metadata") or {}).get("worktree_path") or "")
    if tree and os.path.isdir(tree) and (
        not os.path.isfile(os.path.join(tree, ".git")) or detector.is_valid_worktree_link(tree)
    ):
        return tree, tree, False
    memory = backend.memory_manager
    candidate = str(hint or (memory.get_working_directory(project) if memory else "") or "")
    if not candidate and not previous_temp and project == (backend.current_project or "默认项目"):
        candidate = str(backend.tool_resources.get_workdir() or "")
    if candidate:
        resolved = detector.resolve_workdir_or_main(candidate)
        if resolved and os.path.isdir(resolved):
            root = detector.detect_git(resolved)
            if root and detector.is_worktree(root):
                main = detector.get_main_repo_path(root)
                if main and os.path.isdir(main):
                    return str(main), "", True
            return str(resolved), "", resolved != candidate
    # 和桌面默认项目目录规则一致：只允许预设根的直接子目录。
    base = Path(base_paths.get_default_workspaces_dir(str(base_settings().default_workspaces_dir.value or "")))
    directory = base / project
    if not project or project in (".", "..") or directory.parent != base or directory.resolve().parent != base.resolve():
        raise ValueError("无效的项目目录")
    directory.mkdir(parents=True, exist_ok=True)
    return str(directory), "", True


def _commit_shared_project(manager, previous_sid, expected_run, project):
    if not expected_run or manager.get_member_run_id(previous_sid) != expected_run:
        return False
    manager.set_project_for_run_id(project, expected_run)
    return True


def _commit_legacy_shared_project(manager, previous_sid, team, project):
    if not manager.is_team_member(previous_sid, team) or manager.get_member_run_id(previous_sid, team):
        return False
    manager.set_team_project(project, team_name=team)
    return True


def _prepare_new_session_scope(backend, sid, setup):
    from pathlib import Path

    from ..dependencies import base_paths

    project, temporary = setup["project"], bool(setup.get("temporary"))
    session = backend.get_current_session()
    if session is None or session.session_id != sid:
        raise LookupError("新会话已切换")
    resources, memory = backend.tool_resources, backend.memory_manager
    if resources is None:
        raise RuntimeError("工作目录服务未就绪")
    if temporary:
        workdir = str((Path(base_paths.get_app_data_dir()) / "tmp-sessions" / backend._window_id).resolve())
        Path(workdir).mkdir(parents=True, exist_ok=True)
        roots = [workdir]
    else:
        workdir, _, persist = _activation_workspace(backend, {"project": project}, setup.get("workdir_hint"), previous_temp=True)
        if persist and memory:
            memory.set_working_directory(project, workdir)
        roots = [workdir, *(memory.additional_workspaces(project, workdir) if memory else ())]
    session.is_temp = temporary
    backend._current_project = project
    resources.set_current_project(project)
    resources.set_workdir(workdir)
    return {"project": project, "workdir": workdir, "temporary": temporary, "workspace_roots": roots}


def _sync_startup_workdir(backend, project, sid, hint):
    """启动请求只写当前会话/项目，目录检查和存储访问均在执行进程。"""
    from pathlib import Path

    from ..dependencies import base_paths, base_settings, git_worktree

    if (backend.current_project or "默认项目") != project or (backend._ui_session_id and backend._ui_session_id != sid):
        return None
    resources = backend.tool_resources
    if resources is None:
        return None
    # 首窗可先建镜像、后挂 runner；此期间 SessionManager 的选择仍是权威。
    session = backend.get_current_session()
    selected = backend._ui_session_id or getattr(session, "session_id", "")
    if str(selected or "") != sid or (session is not None and session.is_temp):
        return None
    memory = backend.memory_manager
    workdir = str(hint or (memory.get_working_directory(project) if memory else "") or "")
    base = Path(base_paths.get_default_workspaces_dir(str(base_settings().default_workspaces_dir.value or "")))
    persist = False
    if workdir:
        recovered = git_worktree.GitWorktreeDetector.resolve_workdir_or_main(workdir)
        if recovered and recovered != workdir:
            workdir, persist = str(recovered), True
        elif not recovered:
            directory = Path(workdir).expanduser().absolute()
            roots = (base, Path(base_paths.get_default_workspaces_dir("")))
            if any(root in directory.parents or root == directory for root in roots):
                directory.mkdir(exist_ok=True, parents=True)
    else:
        directory = base / project
        if not project or project in (".", "..") or directory.parent != base or directory.resolve().parent != base.resolve():
            raise ValueError("无效的项目目录")
        directory.mkdir(exist_ok=True, parents=True)
        workdir, persist = str(directory), True
    if persist and memory:
        memory.set_working_directory(project, workdir)
    previous = resources.get_workdir()
    resources.set_workdir(workdir)
    return {
        "workdir": workdir,
        "changed": previous != resources.get_workdir(),
        "workspace_roots": [workdir, *(memory.additional_workspaces(project, workdir) if memory else ())],
    }


class Client:
    """只为绑定的会话保留订阅。无活动接收者时，模型由已保存的选择解析。"""

    def __init__(self, scope_id):
        self.backend = ChatBackend(window_id=scope_id)
        self._window_id = scope_id
        self.listeners = {}
        self.api_turn = None
        self.open_threads = {}  # 仅保留后台会话索引，正文随 runner 释放。
        self.history_activation_generation = 0
        self.disconnect = []

    @property
    def session_manager(self):
        return self.backend.session_manager

    def initialize(self, workdir=None, project=None):
        if project is not None and (not isinstance(project, str) or not project):
            raise ValueError("无效的初始项目")
        self.backend.initialize(
            get_model_config=self._get_current_model_config,
            get_session_model_config=self._get_session_model_config,
            workdir=workdir,
        )
        if project is not None:
            self.backend._current_project = project
            if self.backend.tool_resources is not None:
                self.backend.tool_resources.set_current_project(project)

    def _get_current_model_config(self):
        resolve = self.listeners.get("model")
        return resolve() if resolve else ModelSelection()._get_current_model_config()

    def _base_session_model_config(self, sid):
        resolve = self.listeners.get("session_model")
        if resolve:
            return resolve(sid) or {}
        session = self.backend._session_by_id(sid) if sid else None
        choice = (session.metadata or {}).get("model") if session is not None else None
        return ModelSelection(choice)._get_current_model_config() if choice else self._get_current_model_config()

    def _get_session_model_config(self, sid):
        session = self.backend._session_by_id(sid) if sid else None
        return selection_api.effective_session_config(session, self._base_session_model_config(sid))

    def session_effort(self, sid, *, provider="", model="", effort=None, cycle=False):
        """Read or mutate the owned session, never its frontend projection."""
        backend = self.backend
        if type(cycle) is not bool or (effort is not None and type(effort) is not str) or (cycle and effort is not None):
            return {"ok": False, "error": "无效思考强度操作"}
        if not backend.owns_session(sid):
            return {"ok": False, "error": "会话已关闭，请重新选择"}
        session = backend._session_by_id(sid)
        if session is None:
            return {"ok": False, "error": "会话已关闭，请重新选择"}
        selected = (backend.get_current_session() is session
                    and getattr(backend, "_ui_session_id", sid) in (None, "", sid))
        config = self._base_session_model_config(sid) or {}
        data = selection_api.describe_effort(session, config)
        changed = False
        if cycle:
            if not selected or (provider, model) != (data["provider"], data["model"]):
                return {"ok": False, "error": "模型或会话已变更，请重试"}
            changed = bool(selection_api.cycle_effort(session, config))
        elif effort is not None:
            error = selection_api.set_effort(session, config, provider, model, effort)
            if error:
                return {"ok": False, "error": error}
            changed = True
        if changed and not session.is_temp and backend.history_manager is not None:
            from .history_edits import metadata_for

            # Update only existing history; never create a record for an empty draft.
            backend.history_manager.update_session_by_id(sid, session.messages, metadata=metadata_for(session))
        return {"ok": True, "effort": selection_api.describe_effort(session, config),
                "selected": selected, "changed": changed}

    def selection(self):
        current = self._get_current_model_config() or {}
        return ModelSelection({"config_id": current.get("config_id"), "model_name": current.get("模型名称")})

    def _resolve_provider_config(self, provider, model):
        return self.selection()._resolve_provider_config(provider, model)

    def _resolve_model_config_by_query(self, query, **options):
        return self.selection()._resolve_model_config_by_query(query, **options)

    def _build_agent_tools_schema(self, agent_name=""):
        from ..capabilities.tool_core import _model_schema

        return _model_schema(self.backend.tool_resources)(agent_name)

    def _save_messages_to_session(self, messages, task_prompt=""):
        return self.backend.save_messages_to_session(messages, task_prompt)

    def close(self):
        if self.api_turn is not None:
            try:
                self.backend.bind_service().cancel_request(*self.api_turn)
            except Exception:
                # 连接销毁必须继续释放其它资源。
                from loguru import logger

                logger.exception("本地 API 回合取消失败")
        for stop in reversed(self.disconnect):
            stop()
        self.listeners.clear()
        self.disconnect.clear()
        self.backend.cleanup()

    def _background_runner(self, sid):
        """只旁听当前已打开且归属一致的后台历史，不把执行器挂到桌面窗口。"""
        backend = self.backend
        if not sid or sid != backend._ui_session_id:
            return None
        current = backend.get_current_session()
        if current is None or current.session_id != sid:
            return None
        owner = current.metadata.get("background_owner")
        if not owner:
            return None
        runner = backend.bind_service().runner_of(sid)
        if runner is None or runner is backend.session_runner(sid):
            return None
        if runner.session.session_id == sid and runner.session.metadata.get("background_owner") == owner:
            return runner
        return None

    def _sync_background(self, runner):
        # 不能把执行端的可变对象交给窗口，切换时窗口会回收历史和消息缓存。
        current = self.backend.get_current_session()
        source = runner.session
        # 工具结果可能很大，只复制变化的尾部。前缀仍是窗口自己的独立对象。
        old, new = current.messages, source.messages
        common = next((i for i, (a, b) in enumerate(zip(old, new)) if a != b), min(len(old), len(new)))
        if common != len(old) or common != len(new):
            current.messages = old[:common] + deepcopy(new[common:])
        current.compaction_cache = deepcopy(source.compaction_cache)
        current.compaction_state = deepcopy(source.compaction_state)
        if "model" in source.metadata:
            current.metadata["model"] = deepcopy(source.metadata["model"])

    def _forward_session(self, callback, sid, event):
        runner = self._background_runner(sid)
        if runner is not None:
            if event["type"] in ("messages_updated", "run_finished", "run_stopped"):
                self._sync_background(runner)
            event = dict(event, background_view=True)
        callback(sid, event)

    def subscribe(self, event, callback):
        backend = self.backend
        if event == "notices":
            with ExitStack() as group:
                for key, handler in callback.items():
                    if key not in _NOTICES:
                        raise ValueError("未知会话通知")
                    group.callback(self.subscribe(key, handler))
                return group.pop_all().close
        if event in _NOTICES:
            if event == "ui_session_event":
                callback = partial(self._forward_session, callback)
            channel = getattr(backend, event)
            sub = channel.connect(callback)
            release = partial(channel.disconnect, sub)
        elif event == "turn":
            if not isinstance(callback, dict) or not all(callable(fn) for fn in callback.values()):
                raise TypeError("需要回调表")
            backend.set_all_callbacks(callback)
            release = partial(backend.set_all_callbacks, {})
        elif event in ("model", "session_model", "prepare_attachments"):
            self.listeners[event] = callback
            release = partial(self.listeners.pop, event, None)
        elif event in ("terminal", "terminal_with_request"):
            if event == "terminal_with_request":
                backend.set_session_terminal_hook(callback, include_request_id=True)
            else:
                backend.set_session_terminal_hook(callback)
            release = partial(backend.set_session_terminal_hook, None)
        elif event == "persist":
            backend.set_internal_delivery_persistor(callback)
            release = partial(backend.set_internal_delivery_persistor, None)
        else:
            raise ValueError("未知会话事件")
        self.disconnect.append(release)

        def stop():
            if release in self.disconnect:
                self.disconnect.remove(release)
                release()

        return stop

    def _submit_api_turn(self, sid, request_id, text):
        """一次原子 owner 调用：从权威历史读取、独占挂接并提交明确的请求 ID。"""
        backend = self.backend
        service = backend.bind_service()
        if self.api_turn is not None or not sid or not request_id:
            raise ValueError("无效的本地 API 会话请求")
        status = service.snapshot(sid)
        if status.get("running") or status.get("queued") or service.runner_of(sid) is not None:
            raise RuntimeError("会话已由其他前端接管或正在生成，请稍后重试")
        record = backend.history_manager.get_session_by_session_id(sid, cache_messages=False)
        session = backend._session_from_history_record(sid, record)
        if session is None or session.session_id != sid or session.metadata.get("background_owner"):
            raise PermissionError("无法接管该会话")
        self.api_turn = sid, request_id
        backend._api_session_id, backend._api_request_id = self.api_turn
        backend.set_current_session(session)
        accepted = backend.send_to_session(
            sid, text, session=session, request_id=request_id, title=session.name,
            project=session.originating_project, _interactive_permissions=True, _excluded_tools=("question",),
        )
        if not accepted:
            raise RuntimeError("会话引擎未能接受本次消息")
        return True

    def command(self, name, *args, **kwargs):
        backend = self.backend
        if name == "respond_interaction":
            from ..capabilities.ui_core import _session_interaction

            return _session_interaction(self, bound=True)("respond", window_id=self._window_id, **kwargs)
        if name == "record_composer_history":
            text, attachments = args
            store = backend.session_store
            refs = kwargs.get("session_refs")
            if refs:
                return store.add_input_history(text, attachments, session_refs=refs)
            return store.add_input_history(text, attachments)
        if name == "cleanup_subagent_history":
            # Retention is a backend policy, not an arbitrary frontend storage operation.
            store = backend.session_store
            schedule = getattr(store, "schedule_subagent_cleanup", None)
            if callable(schedule):
                schedule(14)
            else:
                store.clear_old_subagent_tasks(14)
            return True
        if name == "team_activity_v1":
            from .team_inbox import activity

            return activity(backend, *args)
        if name == "team_retry_v1":
            from .team_inbox import retry

            return retry(backend, *args)
        if name == "join_team_member":
            from .team_identity import join

            return join(backend, *args)
        if name == "team_handoff_source":
            from .team_identity import handoff_source

            return handoff_source(backend, *args)
        if name == "transfer_team_member":
            from .team_identity import transfer

            return transfer(backend, *args, **kwargs)
        if name == "team_template_action":
            from .team_templates import template_action

            return template_action(backend, *args, **kwargs)
        if name == "start_team_navigation":
            from .team_navigation import start

            return start(backend, *args, **kwargs)
        if name == "leave_team_navigation":
            from .team_navigation import leave

            return leave(backend, *args, **kwargs)
        if name == "commit_generated_title":
            from .history_contracts import generated_title

            sid, title = args
            return generated_title(
                backend.history_manager, backend._session_by_id(sid), sid, title, owns=backend.owns_session
            )
        if name == "submit_api_turn":
            return self._submit_api_turn(*args, **kwargs)
        if name == "cancel_api_turn":
            if self.api_turn != tuple(args):
                return False
            return backend.bind_service().cancel_request(*self.api_turn)
        if name == "send_message_to_engine" and "_turn_context" in kwargs:
            from .session_actions import edit

            # 命令和技能属于本次请求。排队、拒绝或取消时都不能写入会话供下一轮消费。
            turn = dict(kwargs.pop("_turn_context"))
            prompt = {key: value for key in ("command", "skill") if (value := turn.pop(key, None)) is not None}
            if len(prompt) > 1:
                raise ValueError("技能与命令不能同时提交")
            edit(backend, kwargs["_target_session_id"], "turn", **turn)
            if prompt:
                kwargs["_turn_prompt"] = prompt
        if name == "queue_message":
            return backend.queue_message(*args), True
        if name == "stop_background_view":
            (sid,) = args
            if self._background_runner(sid) is None:
                return False
            return backend.bind_service().stop(sid)
        if name == "persist_session":
            from .session_actions import persist

            return persist(backend, *args, **kwargs)
        if name in ("restore_history", "activate_history"):
            (sid,) = args
            history = backend.history_manager
            activation = name == "activate_history"
            expected = kwargs.get("expected_session_id")
            navigation = kwargs.get("navigation")
            if activation:
                generation = kwargs.get("generation")
                if type(generation) is not int or generation <= getattr(self, "history_activation_generation", 0):
                    return {"status": "stale", "navigation": navigation}
                # 以连接内单调序号拒绝旧提交，即使会话 ID 又回到相同值。
                self.history_activation_generation = generation
                current = backend.get_current_session()
                if (
                    not isinstance(navigation, str) or not navigation or len(navigation) > 64
                    or current is None or current.session_id != expected
                    or backend._ui_session_id not in (None, "", expected)
                ):
                    return {
                        "status": "stale", "navigation": navigation,
                        "current_matches": current is not None and current.session_id == expected,
                        "selected_matches": backend._ui_session_id in (None, "", expected),
                    }
                if type(kwargs.get("dirty", False)) is not bool or type(kwargs.get("pinned", False)) is not bool:
                    raise ValueError("无效的历史保存意图")
                previous_session = current
                previous_project = backend.current_project or "默认项目"
                if not backend.tool_resources:
                    return {"status": "incompatible", "navigation": navigation}
                previous_workdir = backend.tool_resources.get_workdir()
                old_running = backend._is_session_pinned(expected)
                old_worker = self.state("worker", expected) if old_running else None
            if callable(is_archiving := getattr(history, "is_archiving", None)) and is_archiving(sid):
                raise LookupError("会话正在归档")
            # 读盘期间最后一次写入可能刚好结束。记住读取开始时仍持有更新消息的执行器。
            live = backend.session_runner(sid) if backend.session_removal_busy(sid) else None
            ticket = kwargs.get("ticket")
            temporary = activation and kwargs.get("temporary_target") is True
            if temporary:
                retained_temp = backend.__dict__.get("_retained_temp_sessions", {}).get(sid)
                restored = backend._session_by_id(sid) if retained_temp else None
                record = {"project": previous_project}
                if restored is None or not restored.is_temp:
                    raise LookupError("找不到临时会话")
            else:
                record = (
                    history.consume_session_open(sid, ticket)
                    if ticket
                    else history.get_session_by_session_id(sid, cache_messages=False)
                )
                restored = backend._session_from_history_record(sid, record)
            if restored is None or restored.session_id != sid:
                raise LookupError("找不到历史会话")
            if activation:
                project = (record.get("project") or "默认项目")
                meta = restored.metadata or {}
                # 团队身份只取执行端历史与登记表，不接受客户端指定角色。
                if restored.is_temp and not temporary:
                    return {"status": "incompatible", "navigation": navigation}
                target_team = {}
                if record.get("team_run_id"):
                    target_team = {"run_id": str(record["team_run_id"]), "name": str(record.get("team_name") or ""),
                                   "agent": str(record.get("agent_name") or "")}
                    if meta.get("team") and meta["team"] != target_team:
                        return {"status": "legacy_team", "navigation": navigation}
                elif meta.get("team"):
                    # 旧记录列与 metadata 不一致，交给兼容恢复路径协调，绝不猜角色。
                    return {"status": "legacy_team", "navigation": navigation}
                previous_team = previous_session.metadata.get("team") or {}
                supplied = kwargs.get("permission_snapshot")
                # 普通会话也要恢复用户权限；旧团队记录的正文可能尚未带 team metadata。
                team_context = bool(target_team or previous_team or (isinstance(supplied, dict) and supplied.get("agent")))
                previous_agent = backend._ui_agent
                previous_permissions = None
                active_agent = None
                team_manager = None
                if team_context:
                    from ..dependencies import teams

                    team_manager = teams()
                    if target_team:
                        rid, role = target_team.get("run_id"), target_team.get("agent")
                        # 未登记的历史成员仍使用原恢复入口（会建立邮箱与团队生命周期）。
                        member = next((m for m in team_manager.get_members() if m.get("window_id") == sid), None)
                        if not member or member.get("run_id") != rid or member.get("agent_name") != role:
                            return {"status": "legacy_team", "navigation": navigation}
                        if not role or not backend.get_agent(role):
                            return {"status": "incompatible", "navigation": navigation}
                        active_agent = role
                    controller = backend.tool_permission_controller
                    if controller is None:
                        return {"status": "incompatible", "navigation": navigation}
                    previous_agent = backend._ui_agent
                    previous_permissions = controller.snapshot()
                    if not isinstance(supplied, dict):
                        return {"status": "incompatible", "navigation": navigation}
                    if not previous_team:
                        old_member = next((m for m in team_manager.get_members() if m.get("window_id") == expected), None)
                        if old_member and old_member.get("run_id") and old_member.get("agent_name"):
                            from ..dependencies import tools_team_members

                            previous_team = {"run_id": old_member["run_id"], "name": str(old_member.get("team_label") or ""),
                                             "agent": old_member["agent_name"]}
                            tools_team_members.set_session_team_meta(previous_session, **previous_team)
                workdir_hint = kwargs.get("workdir_hint")
                if workdir_hint is not None and not isinstance(workdir_hint, str):
                    raise ValueError("无效的项目目录提示")
                if temporary:
                    import os

                    target_workdir, target_worktree, persist_workdir = retained_temp[1], "", False
                    if not os.path.isdir(target_workdir):
                        raise LookupError("临时工作目录不可用")
                else:
                    workspace_record = record
                    if target_team and not backend._is_session_pinned(sid):
                        shared = team_manager.get_project_for_run_id(target_team["run_id"])
                        if shared and shared != project:
                            project = shared
                            workspace_record = {"project": project}
                            workdir_hint = None
                    target_workdir, target_worktree, persist_workdir = _activation_workspace(
                        backend, workspace_record, workdir_hint, previous_temp=previous_session.is_temp
                    )
                previous_saved = False
                if kwargs.get("dirty") and not old_running and not previous_session.is_temp:
                    from ..core.conversation.message_content import counts_as_session_input
                    from .session_actions import persist

                    has_delivery = any(
                        isinstance(message, dict) and message.get("_hook_injected") is True and message.get("_delivery_id")
                        for message in previous_session.messages
                    )
                    if (any(map(counts_as_session_input, previous_session.messages))
                        or has_delivery or previous_session.metadata.get("_ephemeral_session")):
                        # 正文始终取后端权威会话。仍在运行的会话不得被旧视图覆盖。
                        from ..dependencies import git_worktree

                        previous_tree = ""
                        if previous_workdir:
                            detector = git_worktree.GitWorktreeDetector
                            root = detector.detect_git(previous_workdir)
                            if root and detector.is_worktree(root):
                                previous_tree = root
                        persist(
                            backend, expected, project=previous_project, worktree_path=previous_tree,
                            pinned=kwargs.get("pinned"),
                        )
                        previous_saved = True
                history.flush_async()
            if live is not None and backend.session_runner(sid) is live:
                selected = live.session
            else:
                selected = backend.resolve_session_for_runner(restored)
            if selected is not restored:
                # 在途回复由 runner 持有。下一轮的模型和运行时选择仍以已保存的历史为准。
                for key in ("agent_runtime", "model"):
                    if key in restored.metadata:
                        selected.metadata[key] = restored.metadata[key]
                    elif key == "agent_runtime":
                        selected.metadata.pop(key, None)
                for key, value in restored.metadata.items():
                    selected.metadata.setdefault(key, value)
            if activation and target_team:
                from ..dependencies import tools_team_members

                existing_team = tools_team_members.session_team_meta(selected)
                if backend._is_session_pinned(sid) and existing_team != target_team:
                    return {"status": "legacy_team", "navigation": navigation}
                tools_team_members.set_session_team_meta(selected, run_id=target_team["run_id"],
                                                        name=target_team["name"], agent=target_team["agent"])
            current = backend.set_current_session(selected)
            if (runner := self._background_runner(sid)) and backend._is_session_pinned(sid):
                self._sync_background(runner)
            if activation:
                from loguru import logger

                from ..dependencies import base_settings

                if not target_team:
                    active_agent = base_settings().llm_primary_agent.value or "build"
                    if not backend.get_agent(active_agent) and (agents := backend.get_primary_agents()):
                        active_agent = agents[0].name
                try:
                    # 旧后台 run 自己持有显式会话/工作目录，不随着前台 executor 切换。
                    backend._current_project = project
                    backend.tool_resources.set_current_project(project)
                    backend.tool_resources.set_workdir(target_workdir)
                    backend.set_session_context(sid)
                    if self._background_runner(sid) is None:
                        backend.bind_ui_session(sid, current)
                    if team_context:
                        controller.restore_snapshot(supplied)
                        if target_team:
                            if not backend.apply_agent_permissions(active_agent):
                                raise RuntimeError("成员角色权限未就绪")
                        else:
                            controller.restore_user()
                    if active_agent and backend._ui_agent != active_agent:
                        backend.switch_agent(active_agent)
                    if target_team:
                        backend.ensure_team_start(sid)
                    if persist_workdir and not target_worktree and backend.memory_manager:
                        backend.memory_manager.set_working_directory(project, target_workdir)
                except Exception:
                    # 未完成提交不允许把半绑定状态冒充为已激活；尽力恢复原会话。
                    logger.exception("交互会话绑定失败")
                    try:
                        backend.set_current_session(previous_session)
                        backend._current_project = previous_project
                        backend.tool_resources.set_current_project(previous_project)
                        backend.tool_resources.set_workdir(previous_workdir)
                        backend.set_session_context(expected)
                        backend.bind_ui_session(expected, previous_session)
                        if team_context:
                            controller.restore_snapshot(previous_permissions)
                        if previous_agent and backend._ui_agent != previous_agent:
                            backend.switch_agent(previous_agent)
                        return {"status": "rolled_back", "navigation": navigation}
                    except Exception:
                        logger.exception("交互会话回滚失败")
                        return {"status": "partial", "navigation": navigation}
                ids = self.state("session_ids")
                try:
                    history.release_messages_except(set(ids))
                except Exception:
                    logger.exception("历史缓存释放失败")
                from ..dependencies import teams

                team_scope_known = False
                team_scope = None
                try:
                    manager = teams()
                    team_scope = manager.get_member_run_id(sid) if manager.is_team_member(sid) else None
                    team_scope_known = True
                except Exception:
                    logger.debug("团队视图投影暂不可用")
                # 单轮展示快照，仅对应本次权威会话版本；不向前端开放任意对象。
                simple = {
                    key: self.state(key)
                    for key in ("tools_ready", "memory_ready", "recorder_ready", "hooks_ready", "agent", "engine", "project", "selected")
                }
                simple["session_ids"] = ids
                projection = {
                    "simple": simple,
                    "snapshot": backend.session_snapshot(sid),
                    "runner": self.state("runner", sid),
                    "pinned": backend._is_session_pinned(sid),
                    "worker": self.state("worker", sid) if backend._is_session_pinned(sid) else None,
                    "retry": self.state("worker", sid, details="retry") if backend._is_session_pinned(sid) else None,
                    "recovered": self.settlement(sid).get("recovered", False),
                    "team_scope": team_scope, "team_scope_known": team_scope_known,
                }
                title = ""
                if target_team:
                    from ..core.conversation.chat_session import is_default_title

                    rid = target_team["run_id"]
                    try:
                        title = team_manager.get_team_title_for_run_id(rid) or ""
                        if not title:
                            candidate = str(current.topic_summary or current.name or "").strip()
                            if candidate and not is_default_title(candidate):
                                title = candidate
                            else:
                                ordered = sorted(history.get_team_sessions_by_run_id(rid), key=lambda r: str(r.get("saved_at") or ""))
                                title = next((str(r["title"]).strip() for r in ordered if r.get("title")
                                              and not is_default_title(str(r["title"]))), "")
                            if title:
                                team_manager.set_team_title_for_run_id(title, rid)
                    except Exception:
                        logger.debug("团队标题投影暂不可用")
                    title = title or target_team.get("name") or "default"
                return {
                    "status": "activated", "navigation": navigation, "session_id": sid,
                    "previous_session_id": expected, "project": project,
                    "workdir": target_workdir, "worktree": target_worktree, "temporary": bool(temporary),
                    "workspace_roots": [target_workdir, *(backend.memory_manager.additional_workspaces(project, target_workdir)
                        if backend.memory_manager and not target_worktree and not temporary else [])],
                    "team_context": {"identity": target_team, "agent": active_agent, "title": title,
                                     "permissions": controller.snapshot()} if team_context else None,
                    "ordinary_agent": active_agent if not target_team else None,
                    "previous_saved": previous_saved,
                    "previous_running": bool(old_running and backend._is_session_pinned(expected)),
                    "previous_worker_messages": old_worker.get("messages") if old_worker else None,
                    "session_ids": ids, "display": self.display_state(sid), "projection": projection,
                }
            return current
        if name == "edit_session":
            from .session_actions import edit

            return edit(backend, *args, **kwargs)
        if name in _COMMANDS:
            return _COMMANDS[name](backend, *args, **kwargs)
        if name == "create_team_member":
            from ..core.conversation.team_member import create_team_member

            return create_team_member(backend, *args, **kwargs)
        if name == "initialize":
            return self.initialize(*args, **kwargs)
        if name == "set_session_model":
            return set_session_model(backend, *args, **kwargs)
        if name == "session_effort":
            return self.session_effort(*args, **kwargs)
        if name == "sync_startup_workdir":
            return _sync_startup_workdir(backend, *args)
        if name == "apply_shared_project":
            from ..dependencies import teams

            sid, previous, project, group = args
            manager = teams()
            run, team = group["run"], group["team"]
            session = backend.get_current_session()
            if (session is None or session.session_id != sid or session.is_temp
                    or backend.current_project != previous or not manager.is_team_member(sid, team)
                    or manager.get_member_run_id(sid, team) != run):
                return None
            current = manager.get_project_for_run_id(run, team_name=team) if run else manager.get_team_project(team)
            if current != project:
                return None
            # 接收窗口可能还在延迟初始化；这里只补目录依赖，不创建 runner。
            if backend.memory_manager is None:
                backend._deferred_create_memory_manager()
            if backend.tool_resources is None:
                backend._deferred_create_tool_resources()
            resources = backend.tool_resources
            if resources is None:
                raise RuntimeError("工作目录服务未就绪")
            backend._current_project = project
            resources.set_current_project(project)
            try:
                receipt = _sync_startup_workdir(backend, project, sid, None)
                if receipt is None:
                    raise LookupError("接收项目时会话已切换")
            except Exception:
                backend._current_project = previous
                resources.set_current_project(previous)
                raise
            return receipt
        if name == "select":
            # 旁听时只保留 set_current_session 已建立的订阅，不能再 attach_runner 抢走后台队列。
            if args and self._background_runner(args[0]) is not None:
                return True
            setup = kwargs.pop("new_session_setup", None)
            scope = None
            if setup is not None:
                # Model selection belongs to the ordered select receipt for both kinds of
                # new session. Do not turn ordinary sessions into scoped ones: their
                # workdir policy and SessionStart ownership are different.
                sid = args[0]
                current = backend.get_current_session()
                if current is None or current.session_id != sid or not backend.owns_session(sid):
                    raise LookupError("新会话已切换")
                if "project" in setup:
                    scope = _prepare_new_session_scope(backend, sid, setup)
                if model := setup.get("model"):
                    if set_session_model(backend, sid, model["config_id"], model["model_name"], model["provider_name"]) is None:
                        raise LookupError("新会话模型设置失效")
            runner = backend.bind_ui_session(*args, **kwargs)
            if setup is None:
                return runner is not None
            sid = args[0]
            agent = setup["default_agent"]
            if not backend.get_agent(agent) and (agents := backend.get_primary_agents()):
                agent = agents[0].name
            backend.set_session_context(sid)
            if backend._ui_agent != agent:
                backend.switch_agent(agent)
            backend.set_current_agent(agent)
            ids = self.state("session_ids")
            if setup.get("release_history") and backend.history_manager:
                backend.history_manager.release_messages_except(set(ids))
            result = {"agent": agent, "session_ids": ids, "old_pinned": backend._is_session_pinned(setup["previous_sid"])}
            if scope is not None:
                run = setup.get("shared_project_run")
                team = setup.get("shared_project_team")
                if run or team:
                    from ..dependencies import teams

                    manager = teams()
                    previous = setup["previous_sid"]
                    if run and _commit_shared_project(manager, previous, run, scope["project"]):
                        # run 团队的显示名不是 TeamManager 的存储命名空间。
                        manager.set_team_workdir(scope["workdir"], run_id=run)
                        scope["shared_project"] = {"run": run, "team": "default"}
                    elif not run and _commit_legacy_shared_project(manager, previous, team, scope["project"]):
                        scope["shared_project"] = {"run": "", "team": team}
                if current := backend.get_current_session(sid):
                    backend.trigger_session_start_hook(current)
                record = backend.get_agent(agent)
                result.update(scope, agent_description=getattr(record, "description", ""))
            return result
        if name == "ensure_runner":
            return backend.ensure_session_runner(*args, **kwargs) is not None
        if name == "set_project":
            backend._current_project = args[0]
        elif name == "replace_sessions":
            backend._session_manager = args[0]
        elif name == "queue_hook":
            if args[0].get("_interject"):
                from .session_actions import queue_interjection

                return queue_interjection(backend, args[0].get("_delivery_session_id"), args[0])
            return _put_hook_message(backend._hook_message_queue, args[0])
        elif name == "reload_hooks":
            return backend.hook_manager.reload_global_hooks(*args, **kwargs)
        elif name == "ensure_team_start":
            return backend.ensure_team_start(*args)
        elif name == "invalidate_prompt":
            if backend.chat_engine:
                backend.chat_engine._invalidate_session_system_prompt_cache()
        elif name == "finalize_stop":
            import threading
            from loguru import logger

            closing = kwargs.get("closing")
            if kwargs.get("claimed"):
                # 用户先按停止、随即关窗。原线程仍在等同一轮 worker，只替换尚未领取的回调。
                if pending := self.__dict__.pop("_pending_stop", None):
                    lock, callbacks = pending
                    with lock:
                        if callbacks:
                            callbacks[0] = _closing_stop(backend, closing)
                return
            self.__dict__.pop("_pending_stop", None)
            executor = backend.chat_engine.conversation_executor
            worker = executor.take_stopped_worker()
            if closing is not None and worker is None:
                return
            legacy = worker is not None and getattr(backend.history_manager, "writes_message_log", None) is False
            callbacks = [args[0] if closing is None else _closing_stop(backend, closing)]
            lock = threading.Lock()
            if legacy and closing is None:
                self._pending_stop = (lock, callbacks)

            def finish():
                try:
                    interrupted = executor.finalize_stopped_worker(worker, timeout_ms=None) or []
                except Exception:
                    logger.exception("停止会话时读取消息失败")
                    interrupted = []
                with lock:
                    callback = callbacks.pop()
                if callback is not None:
                    try:
                        callback(interrupted)
                    except Exception:
                        logger.exception("停止会话时提交中断消息失败")

            threading.Thread(target=finish, daemon=not legacy, name="session-finalize").start()
        else:
            raise ValueError("未知会话命令")

    def display_state(self, sid):
        """仅给前台投影提供展示字段。审批、队列内容、工具结果不随每个事件复制。"""
        backend = self.backend
        selected = backend._ui_session_id
        if not sid or sid != selected:
            return {"selected": selected}
        status = backend.session_snapshot(sid)
        history = backend.history_manager
        display = {
            "selected": selected,
            "engine": self.state("engine"),
            "owns": backend.owns_session(sid),
            "pinned": backend._is_session_pinned(sid),
            "archiving": bool(history and history.is_archiving(sid)),
            "run": {k: status[k] for k in ("seq", "running", "queued", "request_id") if k in status},
        }
        # Current idle-view receipt: a newer projection can invalidate the
        # one-turn activation receipt while Qt is mounting a tray. Idle state,
        # error presentation and recovery *presence* remain cheap read-only
        # facts of the newer view, not authorizations to consume a draft.
        if (display["pinned"] is False and status.get("running") is False and status.get("queued") == 0
                and "activity" in status and getattr(backend, "_interject_lock", None) is not None):
            activity = status["activity"]
            with backend._interject_lock:
                pending = any(
                    not item.get("_delivery_session_id") or item["_delivery_session_id"] == sid
                    for item in backend._recovered_interjects
                )
            display["idle_restore"] = {
                "activity": {"state": "error", "error": activity.get("error", "")}
                if isinstance(activity, dict) and activity.get("state") == "error" else None,
                "recovered": pending,
            }
        return display

    def settlement(self, sid):
        backend = self.backend
        display = {}
        # 只随本次结束事件提示空队列，领取、结算仍由原命令执行。
        with backend._interject_lock:
            display["recovered"] = any(
                not item.get("_delivery_session_id") or item["_delivery_session_id"] == sid
                for item in backend._recovered_interjects
            )
        from ..dependencies import teams

        try:
            manager = teams()
            display["team_mail"] = bool(manager.get_running_tasks(sid) or manager.get_pending_tasks(sid))
        except (OSError, LookupError, RuntimeError):
            pass
        return display

    def state(self, name, *args, **kwargs):
        backend = self.backend
        if name == "pending_interaction":
            from ..capabilities.ui_core import _session_interaction

            return _session_interaction(self, bound=True)("pending", window_id=self._window_id, **kwargs)
        if name in _READS:
            return _READS[name](backend, *args, **kwargs)
        if name == "composer_history":
            # Desktop input recall is app-local and intentionally shared between its windows.
            return backend.session_store.get_input_history()
        if name == "message_extras":
            sid, indices = args
            if not sid or sid != backend._ui_session_id or not backend.owns_session(sid):
                raise PermissionError("会话已切换")
            if not isinstance(indices, (list, tuple)) or not indices or any(
                type(index) is not int or index < 0 for index in indices
            ):
                raise ValueError("无效消息索引")
            load = getattr(backend.session_store, "load_msg_extras", None)
            return load(sid, list(dict.fromkeys(indices))) if callable(load) else {}
        if name == "active_view":
            from ..capabilities.session import frontend_view

            sid, = args
            session = backend.session_manager.get_current_session()
            if session is None or session.session_id != sid or not session_access.is_current(backend, sid):
                raise PermissionError("会话已切换")
            return frontend_view(backend, session, {"agent": backend._ui_agent, "project": backend.current_project})
        if name == "selected":
            return backend._ui_session_id
        if name == "sessions":
            return tuple(backend.session_manager.get_all_sessions())
        if name == "session_ids":
            # 列表成员检查不得触发已经释放的会话消息重新加载。
            return tuple(session.session_id for session in backend.session_manager.get_all_sessions())
        if name == "context_usage_by_id":
            # 与普通请求中的 ChatSession 解析使用同一客户端和查找规则。
            # 未命中由前端提交原记录；禁止从另一个窗口借用会话。
            sid, *rest = args
            session = backend._session_by_id(sid)
            if session is None:
                return False, None
            # 处理 API 事件后，前端的快照请求可能还携带上一版镜像中的计数。
            if len(rest) == 1 and session.last_api_prompt_tokens and session.last_api_prompt_from_usage is True:
                kwargs.update(
                    api_prompt_tokens=session.last_api_prompt_tokens,
                    api_message_count=session.last_api_message_count,
                    from_api=True,
                )
            return True, _READS["get_context_usage_snapshot"](backend, session, *rest, **kwargs)
        if name == "session_todos":
            sid, = args
            resources = backend.tool_resources
            if not sid or sid != backend._ui_session_id or resources is None:
                return []
            return resources.window_state_get(f"todo:{sid}", []) or []
        if name == "workspace_team_scope":
            from ..dependencies import teams

            sid, = args
            manager = teams()
            return (manager.get_member_run_id(sid) or "") if manager.is_team_member(sid) else None
        if name == "team_inbox_v1":
            from .team_inbox import inbox

            return inbox(backend, *args)
        if name == "team_management_snapshot":
            from ..dependencies import team_delivery, teams, templates

            sid, = args
            return team_delivery.management_view(teams(), backend._service_instance(), sid,
                                          backend.team_delivery_failures(), templates)
        if name == "team_view_snapshot":
            from ..dependencies import team_delivery, teams

            sid, = args
            return team_delivery.team_view(teams(), backend._service_instance(), sid, backend.team_delivery_failures())
        if name == "owned":
            return frozenset(backend._owned_session_ids) | backend._session_runners.keys()
        if name == "project":
            return backend.current_project
        if name == "agent":
            return backend._ui_agent
        if name == "callbacks":
            return tuple(backend._ui_callbacks_wrapped)
        if name == "memory_ready":
            return backend.memory_manager is not None
        if name == "permissions":
            return backend.tool_permission_controller.snapshot()
        if name == "tools_ready":
            return backend.tool_resources is not None
        if name == "recorder_ready":
            return backend.file_recorder is not None
        if name == "hooks_ready":
            return backend.hook_manager is not None
        if name == "schema":
            return self._build_agent_tools_schema(*args, **kwargs)
        if name == "engine":
            engine = backend.chat_engine
            if engine is None:
                return None
            return {"is_streaming": bool(engine.is_streaming), "current_agent": getattr(engine, "current_agent", "")}
        if name == "runner":
            runner = self._background_runner(args[0]) or backend.session_runner(*args)
            if runner is None:
                return None
            return {"busy": bool(runner.busy), "started_at": getattr(runner, "_run_started_at", None)}
        if name == "worker":
            if args and kwargs.get("details", "round") == "round" and (runner := self._background_runner(args[0])):
                from ..core.conversation.projection import current_round

                get_worker = getattr(runner.engine, "get_current_worker", None)
                worker = get_worker() if callable(get_worker) else None
                return {
                    "started_at": getattr(runner, "_run_started_at", None),
                    "messages": deepcopy(current_round(worker, runner.session)),
                }
            return _worker_state(backend, *args, **kwargs)
        raise ValueError("未知会话状态")


def _worker_state(backend, session_id="", *, details="round"):
    engine = backend._engine_for_session(session_id)
    get_worker = getattr(engine, "get_current_worker", None)
    worker = get_worker() if callable(get_worker) else None
    if worker is None:
        return None
    if session_id and getattr(worker, "session_id", "") not in (session_id, ""):
        return None
    # 切换或停止重发期间，引擎可能暂时仍返回上轮连接。旧引擎没有请求标识。
    request_id = getattr(worker, "_delivery_request_id", "")
    if session_id and details != "cache" and isinstance(request_id, str) and request_id:
        if not backend._service_instance().is_current_request(session_id, request_id):
            return None
    if details == "retry":
        import time

        snapshot = worker.__dict__.get("_retry_snapshot")
        if not snapshot or len(snapshot) == 4:  # 热更新前已在退避的请求
            return snapshot
        reason, attempt, limit, _, deadline = snapshot
        # 负数表示退避已结束，绝对值为本次重试已用秒数。
        return reason, attempt, limit, deadline - time.monotonic()
    if details == "approval":
        return getattr(worker, "_approval_context", None)
    if details == "cache":
        get_stats = getattr(worker, "get_cache_stats", None)
        stats = get_stats() if callable(get_stats) else None
        return dict(stats) if isinstance(stats, dict) else stats.to_dict() if stats else None
    from ..core.conversation.projection import current_round

    phase_chars = {}
    session = backend.get_current_session(session_id or None)
    messages = current_round(worker, session, phase_chars=phase_chars)
    pending = 0
    if count := phase_chars.pop("units", 0):
        sid = session_id or getattr(session, "session_id", "")
        pending = backend._service_instance().pending_preview_units(sid, count)
    return {
        "started_at": getattr(worker, "_run_started_at", None),
        "messages": messages,
        "phase_chars": phase_chars,
        "pending_preview_units": pending,
        "message_turn_id": getattr(worker, "message_turn_id", ""),
        "model_name": getattr(worker, "model_name", ""),
        "config_id": getattr(worker, "model_config_id", ""),
    }


def by_scope(scope_id):
    return next((client for client in tuple(_clients.values()) if client._window_id == scope_id), None)


def by_backend(backend):
    return next((client for client in tuple(_clients.values()) if client.backend is backend), None)


def context(host):
    """会话能力按调用方绑定的作用域路由。未绑定时不借用其他客户端的会话。"""
    scope_id = getattr(host, "_window_id", "")
    return (by_scope(scope_id) if scope_id else None) or host


def command(token, name, *args, **kwargs):
    if name == "attach":
        key = uuid4().hex
        scope_id = kwargs.get("scope_id") or key
        if token or by_scope(scope_id) is not None:
            raise ValueError("会话客户端已经存在")
        _clients[key] = Client(scope_id)
        return key
    if name == "detach":
        client = _clients.pop(token, None)
        if client:
            client.close()
        return None
    return _clients[token].command(name, *args, **kwargs)


def state(token, name, *args, **kwargs):
    return _clients[token].state(name, *args, **kwargs)


def subscribe(token, name, callback):
    return _clients[token].subscribe(name, callback)


_ACTIVITY = frozenset({
    "add_activity_listener", "remove_activity_listener", "list_active", "activity", "dismiss_error",
    "stop", "pending_count", "snapshot", "sweep",
})


def activity(name):
    """每次绑定查询当前服务，避免重置会话服务后读取上一代的活动表。"""
    if name not in _ACTIVITY:
        raise KeyError(name)
    service = ConversationService.get_instance()
    if name == "add_activity_listener":
        def listen(callback):
            service.add_activity_listener(callback)
            return partial(service.remove_activity_listener, callback)

        return listen
    return getattr(service, name)
