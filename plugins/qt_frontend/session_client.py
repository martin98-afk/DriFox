"""只有此适配器使用 Qt 信号传递对话事件。引擎持有执行资源，界面持有连接 ID。"""

from __future__ import annotations

from functools import partialmethod
from copy import deepcopy
from types import SimpleNamespace
from weakref import WeakMethod, proxy, ref

from PyQt5 import sip
from PyQt5.QtCore import QObject, pyqtSignal

from .dependencies import (
    shared_history, backend_connect,
)


def _slot(fn):
    """订阅方销毁后，已排队的消息不能唤醒旧窗口。"""
    try:
        method = WeakMethod(fn)
    except TypeError:
        return fn

    def invoke(*args, **kwargs):
        target = method()
        if target is not None:
            owner = target.__self__
            if not isinstance(owner, QObject) or not sip.isdeleted(owner):
                return target(*args, **kwargs)

    return invoke


def display_state(backend, sid):
    """后台会话或旧连接没有当前窗口的投影，调用方沿用权威查询。"""
    if isinstance(backend, SessionClient):
        return backend.display_state(sid)
    return {}


class SessionList:
    """本地可编辑会话状态。集合变更仍由命令执行。"""

    def __init__(self, client):
        self.client = proxy(client)

    def get_current_session(self):
        return self.client.get_current_session()

    def get_all_sessions(self):
        return list(self.client._read("sessions"))

    def get_session_ids(self):
        try:
            return tuple(self.client._read("session_ids"))
        except ValueError as exc:
            # 桌面与执行进程分别热更新，只有旧后端不认识此只读操作时才回退。
            if str(exc) != "未知会话状态":
                raise
            return tuple(session.session_id for session in self.get_all_sessions())

    def set_current_session(self, session):
        self.client.set_current_session(session)

    def create_new_session(self):
        return self.client.create_session(trigger_hook=False)


def session_ids(manager):
    """纯成员查询走轻量状态；保留其它本机会话管理器的旧接口。"""
    if isinstance(manager, SessionList):
        return manager.get_session_ids()
    return tuple(session.session_id for session in manager.get_all_sessions() or ())


class Workspace:
    def __init__(self, scope_id, transport):
        self.transport = transport
        self.scope_id = scope_id

    def _invoke(self, name, *args, **kwargs):
        return self.transport.workspace(self.scope_id, name, *args, **kwargs)

    set_current_project = partialmethod(_invoke, "set_current_project")
    get_workdir = partialmethod(_invoke, "get_workdir")
    set_workdir = partialmethod(_invoke, "set_workdir")
    clear_session = partialmethod(_invoke, "clear_session")
    get_operations_for_calls = partialmethod(_invoke, "get_operations_for_calls")
    get_all_operations_for_session = partialmethod(_invoke, "get_all_operations_for_session")
    get_operations_for_preview = partialmethod(_invoke, "get_operations_for_preview")
    is_tracked_operation = partialmethod(_invoke, "is_tracked_operation")
    rollback_operations = partialmethod(_invoke, "rollback_operations")


class SessionClient(QObject):
    """本地会话适配器。后台切换、停止和状态读取都沿原连接定向。"""

    ui_session_event = pyqtSignal(str, object)
    session_run_finished = pyqtSignal(str, int)
    background_session_created = pyqtSignal()
    service_question_event = pyqtSignal(str, object)
    session_created = pyqtSignal(str)
    session_changed = pyqtSignal(str)
    session_event = pyqtSignal(str, str, dict)
    session_deleted = pyqtSignal(int)
    messages_updated = pyqtSignal()
    model_input_captured = pyqtSignal(str, str, object)
    stream_started = pyqtSignal()
    stream_chunk = pyqtSignal(str)
    stream_finished = pyqtSignal(str)
    reasoning_content = pyqtSignal(str)
    tool_call_started = pyqtSignal(str, str, dict)
    tool_result_received = pyqtSignal(str, str, dict, object)
    background_tool_result = pyqtSignal(str, str, str, object)
    permission_requested = pyqtSignal(str, str, dict)
    error_occurred = pyqtSignal(str)
    conversation_error = pyqtSignal(dict)
    context_updated = pyqtSignal(int, int)
    tool_resources_ready = pyqtSignal()
    hook_status_changed = pyqtSignal(str, str, bool)

    def __init__(self, window_id, parent, *, transport=None):
        super().__init__(parent)
        self._transport = transport = transport or backend_connect()
        self._controller = None
        self._key = transport.command("", "attach", scope_id=window_id)
        self._workspace = Workspace(window_id, transport)
        self.session_manager = SessionList(self)
        self._bindings = {}
        key = self._key

        def detach():
            # 显式关闭与父控件销毁可能先后到达。不要重复查找已卸载的服务。
            nonlocal key
            if key:
                token, key = key, ""
                try:
                    transport.command(token, "detach")
                except (LookupError, PermissionError, ConnectionError, TimeoutError):
                    # 退出时服务作用域可能已经撤销。
                    pass

        self._detach = detach
        self.destroyed.connect(detach)
        owner = ref(self)

        def relay(name):
            text_signal = name in ("stream_chunk", "reasoning_content", "stream_finished")

            def emit(*values):
                target = owner()
                if key and target is not None and not sip.isdeleted(target):
                    signal = getattr(target, name)
                    # 主窗口通过 turn 接收正文。没有额外订阅者时跳过整段 QString 转换。
                    if not text_signal or target.receivers(signal):
                        signal.emit(*values)

            return emit

        try:
            self._listen("notices", {name: relay(name) for name in _NOTICES})
        except BaseException:
            self.cleanup()
            raise

    def _listen(self, name, callback):
        old = self._bindings.pop(name, None)
        if old:
            old()
        self._bindings[name] = self._transport.subscribe(self._key, name, callback)

    def initialize(self, *, workdir, prepare_attachments=None, project=None):
        options = {"workdir": workdir}
        if project is not None:
            options["project"] = project
        self._send("initialize", **options)
        if prepare_attachments:
            self._listen("prepare_attachments", _slot(prepare_attachments))

    def set_session_terminal_hook(self, fn, *, include_request_id=False):
        # 热重载前后可能更换订阅版本，先释放旧版本，不能让其撤销新订阅。
        for name in ("terminal", "terminal_with_request"):
            if close := self._bindings.pop(name, None):
                close()
        callback = _slot(fn)
        if include_request_id:
            try:
                self._listen("terminal_with_request", callback)
                return
            except ValueError as exc:
                if str(exc) != "未知会话事件":
                    raise
        self._listen("terminal", callback)

    def set_all_callbacks(self, callbacks):
        self._listen("turn", {key: _slot(fn) for key, fn in callbacks.items()})

    def cleanup(self):
        if self._key:
            self._key = ""
            self._bindings.clear()
            self._detach()

    def _send(self, action, *args, **kwargs):
        self.__dict__.pop("_activation_projection", None)
        if action in ("send_message_to_engine", "send_to_session", "deliver_internal_message", "execute_skill"):
            if self._controller is not None:
                self._transport.command(self._key, "permissions", self._controller.snapshot())
        return self._transport.command(self._key, action, *args, **kwargs)

    def install_activation_projection(self, receipt):
        self._activation_projection = receipt

    def clear_activation_projection(self, receipt):
        if self.__dict__.get("_activation_projection") is receipt:
            self.__dict__.pop("_activation_projection", None)

    def _valid_activation_projection(self):
        receipt = self.__dict__.get("_activation_projection")
        if not receipt or not self._key:
            return None
        if not self._transport.state(
            self._key, "navigation_projection_current", receipt["session_id"], receipt["view_revision"]
        ):
            self.clear_activation_projection(receipt)
            return None
        return receipt

    def activation_hint(self, name):
        receipt = self._valid_activation_projection()
        return receipt["projection"].get(name) if receipt else None

    def _read(self, name, *args, **kwargs):
        if self._key:
            if receipt := self._valid_activation_projection():
                projection = receipt["projection"]
                if not args and not kwargs and name in projection["simple"]:
                    return deepcopy(projection["simple"][name])
                if not kwargs and args == (receipt["session_id"],):
                    if name == "session_snapshot":
                        return deepcopy(projection["snapshot"])
                    if name == "runner":
                        return deepcopy(projection["runner"])
                    if name == "is_session_pinned" and "pinned" in projection:
                        return bool(projection["pinned"])
                    if name == "worker" and "worker" in projection:
                        return deepcopy(projection["worker"])
                if name == "worker" and args == (receipt["session_id"],) and kwargs == {"details": "retry"} and "retry" in projection:
                    return deepcopy(projection["retry"])
            return self._transport.state(self._key, name, *args, **kwargs)

    def display_state(self, sid):
        return self._read("display", sid) or {}

    selected_session_id = property(lambda self: self._read("selected"))
    owned_session_ids = property(lambda self: self._read("owned"))
    selected_agent = property(lambda self: self._read("agent"))
    turn_callbacks = property(lambda self: self._read("callbacks"))
    current_project = property(lambda self: self._read("project"), lambda self, value: self._send("set_project", value))
    agents_ready = property(lambda self: self._read("agents_ready"))
    member_options = partialmethod(_read, "member_options")
    task_roles = partialmethod(_read, "task_roles")
    spawn_roles = partialmethod(_read, "spawn_roles")
    workspace_extras = partialmethod(_read, "workspace_extras")
    project_directory = partialmethod(_read, "project_directory")
    select_runtime = partialmethod(_send, "select_runtime")
    remember_directory = partialmethod(_send, "remember_directory")
    history_manager = property(lambda self: shared_history())

    def get_input_history_async(self, settled):
        return self._transport.command(self._key, "query_composer_history", settled)

    def add_input_history(self, text, attachments, *, session_refs=None):
        return self._transport.command(
            self._key, "record_composer_history", text, attachments, session_refs=session_refs
        )

    def load_message_extras(self, sid, indices):
        # Do not invalidate the current activation projection to fetch a card's fields.
        return self._transport.state(self._key, "message_extras", sid, indices)

    def cleanup_subagent_history(self):
        def settled(result, error):
            if error is not None:
                from loguru import logger

                logger.warning(f"[Cleanup] 子代理日志清理异常: {error}")

        return self._transport.command(self._key, "submit_subagent_history_cleanup", settled)

    def project_directory(self, projects):
        return shared_history().frontend_project_directory(list(projects))
    tool_resources = property(lambda self: self._workspace if self._read("tools_ready") else None)
    file_recorder = property(lambda self: self._workspace if self._read("recorder_ready") else None)
    hook_manager = property(lambda self: self if self._read("hooks_ready") else None)

    @property
    def engine_state(self):
        state = self._read("engine")
        return SimpleNamespace(**state) if state else None

    def session_runner(self, sid):
        state = self._read("runner", sid)
        return SimpleNamespace(session_id=sid, **state) if state else None

    def worker_state(self, sid="", **kwargs):
        return self._read("worker", sid, **kwargs)

    def apply_agent_permissions(self, name):
        applied = self._send("apply_agent_permissions", name)
        if applied and self._controller is not None:
            self._controller.restore_snapshot(self._read("permissions"))
        return applied

    set_session_model = partialmethod(_send, "set_session_model")
    session_effort = partialmethod(_send, "session_effort")
    bind_ui_session = partialmethod(_send, "select")

    def apply_shared_project_async(self, sid, previous, project, group, settled):
        return self._transport.command(self._key, "submit_shared_project", settled, sid, previous, project, group)

    def bind_ui_session_async(self, sid, session, settled, **options):
        self.__dict__.pop("_activation_projection", None)
        return self._transport.command(self._key, "submit_select_session", settled, sid, session, **options)

    ensure_session_runner = partialmethod(_send, "ensure_runner")
    reload_global_hooks = partialmethod(_send, "reload_hooks")
    ensure_team_start = partialmethod(_send, "ensure_team_start")
    tools_schema = partialmethod(_read, "schema")
    def set_tool_permission_controller(self, controller):
        self._controller = controller
        self._send("permissions", controller.snapshot())

    ensure_deferred_components = partialmethod(_send, "ensure_deferred_components")
    create_session = partialmethod(_send, "create_session")

    def create_session_async(self, settled, **options):
        self.__dict__.pop("_activation_projection", None)
        return self._transport.command(self._key, "submit_create_session", settled, **options)

    create_detached_session = partialmethod(_send, "create_detached_session")
    register_owned_session = partialmethod(_send, "register_owned_session")
    retry_team_delivery = partialmethod(_send, "retry_team_delivery")

    trigger_session_start_hook = partialmethod(_send, "trigger_session_start_hook")
    trigger_session_event = partialmethod(_send, "trigger_session_event")
    forget_session = partialmethod(_send, "forget_session")
    set_current_session = partialmethod(_send, "set_current_session")
    switch_session = partialmethod(_send, "switch_session")
    set_session_context = partialmethod(_send, "set_session_context")
    reset_project_context_dedup = partialmethod(_send, "reset_project_context_dedup")
    send_to_session = partialmethod(_send, "send_to_session")

    persist_session = partialmethod(_send, "persist_session")

    def edit_session(self, session, operation, **values):
        return self._send("edit_session", session.session_id, operation, **values)

    def commit_generated_title(self, sid, title, done):
        return self._transport.command(self._key, "commit_generated_title", done, sid, title)

    def refresh_management_session(self, sid, settled):
        self._transport.command(self._key, "refresh_management_session", settled, sid)

    edit_queued = partialmethod(_send, "edit_queued")

    def queue_message(self, sid, request_id, text, options, *, _settled):
        policy = self._controller.snapshot() if self._controller is not None else None
        self._transport.command(
            self._key, "queue_message", _settled, sid, request_id, text, options, _permission_snapshot=policy
        )

    def send_message_to_engine(self, text, *, _settled=None, **kwargs):
        if _settled is None:
            return self._send("send_message_to_engine", text, **kwargs)
        if self._controller is not None:
            kwargs["_permission_snapshot"] = self._controller.snapshot()
        self._transport.command(self._key, "submit_message", _settled, text, **kwargs)
        return None

    def stop_background_view(self, sid):
        current = self.session_manager.get_current_session()
        if current is None or current.session_id != sid or not current.metadata.get("background_owner"):
            return False
        return self._send("stop_background_view", sid)

    deliver_internal_message = partialmethod(_send, "deliver_internal_message")
    save_messages_to_session = partialmethod(_send, "save_messages_to_session")
    forget_internal_delivery = partialmethod(_send, "forget_internal_delivery")
    switch_agent = partialmethod(_send, "switch_agent")
    set_current_agent = partialmethod(_send, "set_current_agent")
    stop_streaming = partialmethod(_send, "stop_streaming")
    cancel_streaming = partialmethod(_send, "cancel_streaming")
    cleanup_worker = partialmethod(_send, "cleanup_worker")
    provide_question_answer = partialmethod(_send, "provide_question_answer")
    approve_tool_permission = partialmethod(_send, "approve_tool_permission")
    decide_tool_permission = partialmethod(_send, "decide_tool_permission")
    deny_tool_permission = partialmethod(_send, "deny_tool_permission")
    execute_skill = partialmethod(_send, "execute_skill")
    withdraw_interject = partialmethod(_send, "withdraw_interject")
    reclaim_pending_interjects = partialmethod(_send, "reclaim_pending_interjects")
    take_recovered_interjects = partialmethod(_send, "take_recovered_interjects")
    def prepare_startup_async(self, name, settled=None):
        def ready(result, error):
            if error is not None:
                from loguru import logger

                logger.warning(f"启动准备 {name} 失败: {error}")
            if settled is not None:
                settled(result, error)

        return self._transport.command(self._key, "submit_startup_preparation", ready, name)


    prepare_memory = partialmethod(_send, "prepare_memory")
    prepare_tools = partialmethod(_send, "prepare_tools")
    prepare_engines = partialmethod(_send, "prepare_engines")
    warm_git = partialmethod(_send, "warm_git")
    warm_lsp = partialmethod(_send, "warm_lsp")
    queue_hook = partialmethod(_send, "queue_hook")
    finalize_stop = partialmethod(_send, "finalize_stop")
    invalidate_prompt = partialmethod(_send, "invalidate_prompt")

    owns_session = partialmethod(_read, "owns_session")
    get_current_session = partialmethod(_read, "get_current_session")
    get_primary_agents = partialmethod(_read, "get_primary_agents")
    get_agent = partialmethod(_read, "get_agent")
    create_team_member = partialmethod(_send, "create_team_member")
    active_allowed = partialmethod(_read, "active_allowed")
    lifecycle_status = partialmethod(_read, "lifecycle_status")
    active_view = partialmethod(_read, "active_view")
    session_snapshot = partialmethod(_read, "session_snapshot")
    pending_interaction = partialmethod(_read, "pending_interaction")
    respond_interaction = partialmethod(_send, "respond_interaction")
    approval_state = partialmethod(_read, "approval_state")
    session_removal_busy = partialmethod(_read, "session_removal_busy")
    get_session_project = partialmethod(_read, "get_session_project")
    get_session_workdir = partialmethod(_read, "get_session_workdir")
    get_context_usage_snapshot = partialmethod(_read, "get_context_usage_snapshot")
    get_last_cache_stats = partialmethod(_read, "get_last_cache_stats")

    def restore_history(self, sid, *, ticket=None):
        return self._send("restore_history", sid, ticket=ticket)

    def supports_history_activation(self):
        return self._read("supports_history_activation") is True

    def query_history_pinned(self, sid, settled):
        return self._transport.command(self._key, "query_history_pinned", settled, sid)

    def team_view(self, sid):
        cached_sid, snapshot = self.__dict__.get("_team_view", ("", {}))
        return snapshot if cached_sid == sid else {}
    def query_team_view(self, sid, settled):
        def save(snapshot, error):
            if error is None and isinstance(snapshot, dict):
                self._team_view = (sid, snapshot)
            settled(snapshot, error)
        return self._transport.command(self._key, "query_team_view", save, sid)

    def sync_startup_workdir_async(self, project, sid, hint, settled):
        return self._transport.command(self._key, "submit_startup_workdir", settled, project, sid, hint)

    def query_session_todos(self, sid, settled):
        return self._transport.command(self._key, "query_session_todos", settled, sid)

    def query_workspace_team_scope(self, sid, settled):
        return self._transport.command(self._key, "query_workspace_team_scope", settled, sid)

    def join_team_member(self, sid, role):
        return self._transport.command(self._key, "join_team_member", sid, role)

    def team_handoff_source(self, sid):
        return self._transport.command(self._key, "team_handoff_source", sid)

    def transfer_team_member(self, sid, source, *, persist=True):
        return self._transport.command(self._key, "transfer_team_member", sid, source, persist=persist)

    def start_team_navigation(self, sid, name, roles, model, settled, *, link_origin=False):
        return self._transport.command(
            self._key, "start_team_navigation", settled, sid, name, roles, model, link_origin=link_origin,
        )

    def leave_team_navigation(self, sid, expected, settled, **options):
        return self._transport.command(self._key, "leave_team_navigation", settled, sid, expected, **options)

    def team_template_action(self, action, settled, *, sid="", name="", confirmed_roles=None, model=None):
        options = {"confirmed_roles": confirmed_roles, "model": model} if action == "load" else {}
        return self._transport.command(self._key, "team_template_action", settled, action, sid, name, **options)

    def query_team_inbox(self, sid, settled):
        return self._transport.command(self._key, "query_team_inbox", settled, sid)

    def submit_team_activity(self, sid, run_id, state, settled):
        return self._transport.command(self._key, "team_activity_v1", settled, sid, run_id, state)

    def submit_team_retry(self, sid, run_id, settled):
        return self._transport.command(self._key, "team_retry_v1", settled, sid, run_id)

    def query_team_management(self, sid, settled):
        return self._transport.command(self._key, "query_team_management", settled, sid)
    def activate_history_async(self, sid, *, expected_session_id, navigation, ticket, settled, dirty=False, pinned=False, workdir_hint=None, temporary_target=False):
        return self._transport.command(
            self._key, "submit_history_activation", settled, sid,
            expected_session_id=expected_session_id, navigation=navigation, ticket=ticket, dirty=dirty, pinned=pinned,
            workdir_hint=workdir_hint, temporary_target=temporary_target,
            permission_snapshot=self._controller.snapshot() if self._controller is not None else None,
        )

    resolve_session_for_runner = partialmethod(_read, "resolve_session_for_runner")
    session_by_id = partialmethod(_read, "session_by_id")
    is_session_pinned = partialmethod(_read, "is_session_pinned")
    internal_delivery_is_busy = partialmethod(_read, "internal_delivery_is_busy")


# 只取本适配器声明的后端通知，排除 QObject 自带信号和子类私有信号。
_NOTICES = tuple(name for name, value in vars(SessionClient).items() if isinstance(value, pyqtSignal))
