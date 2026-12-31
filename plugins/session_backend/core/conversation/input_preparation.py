"""会话输入规范化、消息写入和工具快照。"""

import copy
import threading
from typing import Dict, List

from loguru import logger

from ...dependencies import dispatch, schemas as _schemas_service
from .message_content import unanswered_team_mail


def _copy_tools(tools: List[Dict]) -> List[Dict]:
    # 热更新时旧服务仍可能在处理前一轮，保留原深拷贝路径。
    clone = getattr(_schemas_service, "copy_tool_schemas", copy.deepcopy)
    return clone(tools)


class InputPreparation:
    """宿主会话输入端口，由运行时指定输入钩子并调度。

    负责：hook 触发、session 注入、工具快照获取和请求消息构建。
    所有操作不涉及 GUI，可以在非主线程安全执行。

    主线程等待期间继续处理回调和定时任务，非主线程直接等待完成通知。
    """

    user_added = dispatch.Event()
    finished = dispatch.Event()

    def __init__(
        self,
        *,
        hook_mgr,
        session,
        user_text: str,
        content_to_store,
        user_prompt_ctx: dict | None,
        pre_user_ctx: dict | None,
        post_user_ctx: dict | None,
        llm_config: dict,
        adapter,
        current_agent: str | None,
        window_workdir: str,
        agent_manager,
        tool_resources,
        tools_provider=None,
        hook_event: str | None = None,
        team_mail: dict | None = None,
        image_attachments: list | None = None,
        input_attachments: list | None = None,
        turn_id: str | None = None,
        delivery_id: str | None = None,
        hook_injected: bool = False,
        raw_input_text: str | None = None,
        session_refs: list | None = None,
        ephemeral: bool = False,
    ):
        super().__init__()
        self._hook_mgr = hook_mgr
        self._session = session
        self._user_text = user_text
        self._content_to_store = content_to_store
        self._user_prompt_ctx = user_prompt_ctx
        self._pre_user_ctx = pre_user_ctx
        self._post_user_ctx = post_user_ctx
        self._llm_config = llm_config
        self._adapter = adapter
        self._current_agent = current_agent
        self._window_workdir = window_workdir
        self._agent_manager = agent_manager
        self._tool_resources = tool_resources
        # 工具 schema 提供方：优先走引擎的会话级快照（会话内冻结，
        # 插件热重载不换代）；未传时回退到自聚合（子智能体等旧调用点）。
        self._tools_provider = tools_provider
        self._hook_event = hook_event
        self._team_mail = team_mail
        self._image_attachments = image_attachments
        self._input_attachments = input_attachments
        self._turn_id = turn_id
        self._delivery_id = delivery_id
        self._hook_injected = hook_injected
        self._raw_input_text = raw_input_text
        self._session_refs = session_refs
        self._ephemeral = ephemeral

        # 结果
        self._messages: list = []
        self._available_tools: list = []
        self._error: str | None = None

        # 线程安全锁（保护 _session.messages 写入）
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._done = threading.Event()
        self._events = ("UserPromptSubmit", "PreUserMessage", "PostUserMessage")

    def start(self, runtime):
        schedule = getattr(runtime, "prepare_input", None)
        if schedule is None:
            self.run(())
        else:
            schedule(self.run)

    def isRunning(self):
        return not self._done.is_set()

    def requestInterruption(self):
        self._stop.set()

    def isInterruptionRequested(self):
        return self._stop.is_set()

    def run(self, events=("UserPromptSubmit", "PreUserMessage", "PostUserMessage")):
        try:
            self._events = events
            if not self.isInterruptionRequested():
                self._do_hooks_and_build()
        except Exception as exc:
            logger.exception("[InputPreparation] 输入处理失败")
            self._error = str(exc)
        finally:
            self._done.set()
            self.finished.emit()

    def _do_hooks_and_build(self):
        """执行 hooks → 注入 session → build_messages → tools"""
        from ...dependencies import session_reference_api
        ReferencedContext = session_reference_api.ReferencedContext
        from .backend import _inject_hook_to_session

        snapshots = {}
        hook_mgr = self._hook_mgr
        session = self._session
        user_text = self._user_text
        window_workdir = self._window_workdir

        # 在后台预处理阶段重载。失败时不能运行会修改历史的钩子，临时请求也不能丢失上下文。
        if getattr(session, "messages_released", False) is True:
            session.ensure_messages(required=True)

        # ---- 辅助：触发 hook 并注入 session ----
        def _trigger_and_inject(event_name, extra_context, inject_to_session):
            if event_name not in self._events or hook_mgr is None or inject_to_session is None:
                return
            ctx = {
                "project_root": window_workdir,
                "current_role": "primary",
                "is_subagent_call": False,
            }
            if extra_context:
                ctx.update(extra_context)
            results = hook_mgr.trigger_event(
                event_name,
                context=ctx,
                current_message=user_text,
                trigger_async=False,
            )
            with self._lock:
                if self.isInterruptionRequested():
                    return
                for r in results:
                    if r.success and r.output:
                        _inject_hook_to_session(inject_to_session, event_name, r.output, r.status_message)
                        if event_name == "PreUserMessage" and isinstance(r.output, ReferencedContext):
                            snapshots.update(r.output.snapshots)

        # 可靠内部投递（子代理完成/进展、其它 session.send hook）已经由
        # 生产端完成上下文分类。它不能再次触发用户输入 hooks，否则会把
        # 系统通知当成用户发言，产生额外 hook 消息甚至再次注入子代理。
        # 同一封独立来信重试时复用原输入和提交钩子，避免上下文和历史多出一轮。
        retry_mail = (
            self._hook_event == "TeamMail"
            and not self._hook_injected
            and unanswered_team_mail(session.messages, self._team_mail) is not None
        )
        if not self._hook_injected and not retry_mail:
            # ---- 1. UserPromptSubmit hooks ----
            _trigger_and_inject("UserPromptSubmit", self._user_prompt_ctx, session)

            # ---- 2. PreUserMessage hooks ----
            if self.isInterruptionRequested():
                return
            _trigger_and_inject("PreUserMessage", self._pre_user_ctx, session)

        # ---- 3. 添加用户消息 ----
        with self._lock:
            if self.isInterruptionRequested():
                return
            _add_kwargs = {}
            if self._turn_id:
                _add_kwargs["_turn_id"] = self._turn_id
            if self._hook_event:
                _add_kwargs["_hook_event"] = self._hook_event
                if self._hook_event == "TeamMail" and self._team_mail:
                    _add_kwargs["_team_mail"] = self._team_mail
            if isinstance(self._delivery_id, str) and self._delivery_id:
                _add_kwargs["_delivery_id"] = self._delivery_id
            if self._hook_injected:
                _add_kwargs["_hook_injected"] = True
            if self._image_attachments:
                _add_kwargs["_image_attachments"] = self._image_attachments
            if self._input_attachments:
                _add_kwargs["_input_attachments"] = self._input_attachments
            if self._session_refs:
                _add_kwargs["_session_refs"] = self._session_refs
                _add_kwargs["_session_snapshots"] = snapshots
            if self._raw_input_text is not None:
                _add_kwargs["_raw_input_text"] = self._raw_input_text
            duplicate_delivery = retry_mail
            if self._hook_injected and isinstance(self._delivery_id, str) and self._delivery_id:
                duplicate_delivery = any(
                    isinstance(message, dict)
                    and message.get("_delivery_id") == self._delivery_id
                    and message.get("_hook_injected") is True
                    for message in session.messages
                )
            if not self._ephemeral and not duplicate_delivery:
                # 交接自动继续等系统触发：消息只进本轮请求，不写 session（不渲染、不进历史）
                session.add_user_message(content=self._content_to_store, **_add_kwargs)
                self.user_added.emit()

        # ---- 4. PostUserMessage hooks ----
        if not self._hook_injected and not retry_mail:
            _trigger_and_inject("PostUserMessage", self._post_user_ctx, session)

        # ---- 5. 获取 tool schema ----
        session_id = str(getattr(self._session, "session_id", "") or "")
        # 防御式取值：__new__ 构造的测试桩不经过 __init__
        _tools_provider = getattr(self, "_tools_provider", None)
        if _tools_provider is not None:
            # 引擎会话级快照：会话内冻结，保证 tools 前缀稳定（不随热重载漂移）
            snapshot = _tools_provider(session_id)
            if isinstance(snapshot, dict):
                self._available_tools = _copy_tools(snapshot["tools"])
            else:
                self._available_tools = snapshot
        elif self._current_agent:
            self._available_tools = self._agent_manager.get_agent_tools_schema(
                self._current_agent,
                builtin_tools=self._tool_resources._builtin_tools if self._tool_resources else None,
                session_id=session_id,
            )
        else:
            schemas = _schemas_service.get_builtin_tools_schema(
                self._agent_manager,
                builtin_tools=self._tool_resources._builtin_tools if self._tool_resources else None,
                session_id=session_id,
            )
            self._available_tools = _schemas_service.compact_tool_schemas(schemas)

        # ---- 6. build_messages ----
        if self.isInterruptionRequested():
            return
        self._messages = self._adapter.build_messages(
            self._session,  # 使用捕获的 session，避免 loop.exec() 期间会话切换导致不一致
            self._llm_config,
            current_agent=self._current_agent,
        )
        if self._ephemeral and self._user_text:
            # session 里没有这条消息（未写盘），但本轮请求需要一条 user 消息驱动生成
            self._messages.append({"role": "user", "content": self._user_text})
