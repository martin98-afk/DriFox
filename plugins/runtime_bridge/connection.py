"""按会话绑定运行时。只转发事件和受权操作，没有工作线程、推理循环或模型 SDK。"""

import copy
import json
import os
import threading
import time
from functools import lru_cache
from pathlib import Path
from typing import Any

from loguru import logger

from .dependencies import (
    tools_results,
    agent_runtime_api,
    begin_observation,
    broker_api,
    conversation_hooks,
    dispatch,
    sandbox,
    sandbox_config,
    session_events_api,
    session_interaction_api,
    tool_hooks,
    tools_registry,
)
from .execution.external import ExternalCalls
from .execution.rounds import RuntimeRounds


@lru_cache(maxsize=1)
def _connection_type(base, interaction, signals, hooks, event):
    """每代按当前契约组合一次。存量连接保留所属代，下一代不再引用旧基类。"""

    class BoundConnection(base, interaction, signals, hooks):
        finished = event()
        tool_checkpoint = event()

    return BoundConnection


class _PreviewText:
    """按批合并小片段，读取时才拼出全文；重复预览直接复用上次的快照。"""

    def __init__(self, lock: threading.RLock) -> None:
        self._lock = lock
        self._blocks: list[str] = []
        self._tail: list[str] = []

    def __bool__(self) -> bool:
        return bool(self._blocks or self._tail)

    def append(self, text: str) -> None:
        if text:
            with self._lock:
                self._tail.append(text)
                if len(self._tail) == 128:
                    self._blocks.append("".join(self._tail))
                    self._tail.clear()

    def snapshot(self) -> str:
        with self._lock:
            if self._tail or len(self._blocks) > 1:
                self._blocks[:] = ["".join((*self._blocks, *self._tail))]
                self._tail.clear()
            return self._blocks[0] if self._blocks else ""


def _turn_image_count(messages):
    """只比较本轮用户图片数量。运行时可改变块格式或追加 Hook 消息。"""
    count = 0
    for message in reversed(messages):
        if message.get("role") == "assistant":
            break
        if message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, list):
            count += sum(
                isinstance(block, dict) and block.get("type") in ("image_ref", "image_url", "image", "input_image")
                for block in content
            )
    return count


class RuntimeConnection(ExternalCalls, RuntimeRounds):
    """本轮信号与审批实现随新连接绑定，执行线程由运行时提供。"""

    tool_checkpoint: Any  # 由 _connection_type 按当前代的 dispatch.Event 绑定。

    def __new__(cls, *args, **kwargs):
        bound = _connection_type(
            cls,
            session_interaction_api.SessionInteraction,
            session_events_api.TurnSignals,
            conversation_hooks.ConversationHooks,
            dispatch.Event,
        )
        return object.__new__(bound)

    def __init__(
        self,
        runtime,
        *,
        messages,
        session_messages,
        llm_config,
        tools,
        session_id,
        permission_cache,
        permission_check_callback,
        tool_resources,
        tool_start_callback,
        **options,
    ):
        self.agent_runtime = runtime
        self.options = options
        self._interjections = options.get("interjections")
        self._delivery_request_id = self._interjections.request_id if self._interjections else ""
        self._client = None
        self.session_id = session_id
        self._messages = messages
        self._current_session_messages = list(session_messages)
        self._initial_message_count = len(self._current_session_messages)
        # 绑定提问时的持久标识，切回会话时不能从工具消息的执行 ID 或后续插话反推。
        self.message_turn_id = next(
            (m.get("_turn_id") or "" for m in reversed(self._current_session_messages)
             if m.get("role") == "user" and not m.get("_hook_injected")),
            "",
        )
        self.model_name = str(llm_config.get("模型名称") or llm_config.get("model") or "")
        self.model_config_id = str(llm_config.get("config_id") or "")
        self._current_tool_calls = {}
        self._llm_config = llm_config
        self._tools = self.tools = tools or []
        self._loop_policy_id = options.get("loop_policy_id")
        from .dependencies import session_options

        policy = options.get("hook_policy")
        self._hook_policy = policy if isinstance(policy, session_options.HookPolicy) else session_options.HookPolicy.ALL
        self._hook_policy_id = options.get("hook_policy_id") or {
            session_options.HookPolicy.NONE: "none",
            session_options.HookPolicy.TOOL_EVENTS_ONLY: "tool_only",
        }.get(self._hook_policy)
        self._permission_cache = permission_cache
        self.permission_check_callback = permission_check_callback
        self._permission_serializer = threading.Lock()
        self._approval_broker = broker_api.ApprovalBroker()
        self._approval_context = None
        self._question_pending = self._pending_answer = None
        self._answer_event = threading.Event()
        self._is_cancelled = self._tool_execution_cancelled = False
        self._guard_exempt = False
        self.tool_resources = tool_resources
        self.tool_start_callback = tool_start_callback
        self._session = None
        self._closed = threading.Event()
        self._observation = None
        self._request_prompt = 0
        self._request_limit = 0
        self._lock = threading.RLock()
        self._calls = {}
        self._results = {}
        self._mcp_targets = {}
        self._batch = {}
        self.tool_messages = {}
        self._started = set()
        # 合并投递会改变回调次数。正文和思考按字符计，阶段结束占一个单位。
        self._preview_units = 0
        self._reset_preview()
        self._retry_pending = False
        self.retry_status.connect(self._mark_retry, mode="direct")
        self._answer = ""
        self._last_usage = {}
        self.last_active = time.monotonic()
        self._session_events = None
        self._entries = {}
        self._native = set()
        self._hook_output = []
        self._blocked = set()
        self._invalid = {}
        self._continuation = False
        from .execution.tool_progress import ToolProgress

        self._progress = ToolProgress()
        self._failure_reason = ""
        self._read_batch = None
        self._fired = set()
        self._hook_policy_obj = None
        self._cwd = None
        self._snapshot_started = False
        self._turn_snapshot = None

    def start(self):
        try:
            self._session_events = session_events_api.TurnEvents(
                self.session_id, ticket=getattr(self, "_session_ticket", None)
            )
            if self._session_events.rejected:
                self._close("")
                return
            self._permission_cache.clear_round()
            resolve = getattr(self.tool_resources, "_resolve_session_workdir", None)
            wd = (
                resolve(self.session_id)
                if callable(resolve)
                else getattr(self.tool_resources, "get_workdir", lambda: "")()
            )
            self._cwd = Path(wd).resolve() if wd else None
            registry = tools_registry()
            available = {}
            requested = set(getattr(self.agent_runtime, "native_tools", ()))
            for schema in self._tools:
                fn = schema.get("function", schema)
                name = fn.get("name")
                if not name or name in available:
                    continue
                entry = registry.get(name)
                self._entries[name] = entry
                available[name] = fn
                if (
                    name in requested
                    and self._cwd
                    and getattr(entry, "source", "") in ("plugin:system-core", "builtin")
                ):
                    if not sandbox.os_sandbox_requested(sandbox_config()):
                        self._native.add(name)
            deferred = []
            for name in self.options.get("deferred_tools", ()):
                if name not in available and (entry := registry.get(name)) is not None:
                    self._entries[name] = entry
                    deferred.append(name)
            config = dict(
                deferred=deferred,
                session_id=self.session_id,
                turn_id=self._session_events.turn_id,
                message_turn_id=self.message_turn_id,
                cwd=str(self._cwd or ""),
                messages=copy.deepcopy(self._messages),
                tools=copy.deepcopy(list(available.values())),
                native=sorted(self._native),
                ordered_tools=[
                    name for name, entry in self._entries.items()
                    if (getattr(entry, "metadata", None) or {}).get("ordered_calls")
                ],
                temporary=getattr(self, "runtime_temporary", False),
                state=self.options.get("runtime_state", {}),
            )
            self._observation = begin_observation(self.agent_runtime, config)
            services = agent_runtime_api.RuntimeServices(
                self._emit,
                self._invoke,
                self._authorize,
                self._cancelled,
                self._model_info,
                self._complete,
                self._pending,
                self._close,
                self._hook,
            )
            self._session = self.agent_runtime.create_session(config, services)
            logger.info(f"[AgentRuntime] start session={self.session_id[:12]} provider={self.agent_runtime.id}")
            self._session.start()
        except Exception as exc:
            logger.exception("[AgentRuntime] 会话启动失败")
            self._close(str(exc) or type(exc).__name__)

    def _tool_target(self, cid, name, args):
        from .dependencies import tool_loading

        registry = tools_registry()
        if name not in self._entries or self._entries[name] is not registry.get(name):
            raise PermissionError("工具未绑定或已更新")
        call = {"id": cid, "function": {"name": name, "arguments": copy.deepcopy(args)}}
        resolved = registry.resolve_forwarded_call(call)
        target = resolved["function"]["name"]
        if resolved is not call:
            params = json.loads(resolved["function"]["arguments"])
            self._calls[cid] = (target, copy.deepcopy(params))
        review = self._session_events.review
        if resolved is not call or (review and review.readback):
            blocked = self.tool_resources._denied_tools_for_call(None, self.session_id)
            if not tool_loading.can_discover(target, self.session_id, blocked):
                raise PermissionError("当前角色或助手档位不允许调用该工具。")
        if resolved is call:
            return {}
        if target.startswith("mcp__") and registry.get(target) is None:
            # 会话中途显式启用的 MCP 不在初始工具表。只绑定本次中转，审批后由执行器复核连接和工具。
            manager = getattr(getattr(self.tool_resources, "_builtin_tools", None), "mcp_manager", None)
            binding = manager.nested_target(target) if manager else None
            if not binding:
                raise PermissionError("MCP 工具未启用或已断开")
            self._mcp_targets[cid] = binding[1]
        elif target not in self._entries or self._entries[target] is not registry.get(target):
            raise PermissionError("中转目标未绑定或已更新")
        errors = []
        if not self._host_permission(name, args, cid, self._session_events.turn_id, errors, nested=True):
            raise InterruptedError("已中止")
        if errors:
            raise PermissionError(errors[-1]["content"])
        return {"target": {"name": target, "arguments": params, "native": target in self._native}}

    def _hook(self, event, data):
        """提供已有规则的单次调用，调度时机和是否继续执行由运行时决定。"""
        if self._closed.is_set() or (self._is_cancelled and event != "Stop"):
            raise InterruptedError("会话已结束")
        if event == "PreAssistantMessage" and not self._snapshot_started:
            from .dependencies import turn_snapshot

            self._snapshot_started = True
            if self._cwd:
                self._turn_snapshot = turn_snapshot.TurnSnapshots.start(self._cwd)
        if event in ("PreAssistantMessage", "PostAssistantMessage", "Stop"):
            output = []
            reason = self._assistant_hook(event, output, self._current_session_messages, data)
            if event == "Stop" and output:
                self._continuation = True
            self._hook_output.extend(output)
            return {"reason": reason, "injected": len(output)}
        if event not in ("PreToolUse", "PostToolUse"):
            raise ValueError(event)
        from .dependencies import hook_policy_api

        PreToolUseEvent = hook_policy_api.PreToolUseEvent
        PostToolUseEvent = hook_policy_api.PostToolUseEvent
        _check_team_member = conversation_hooks.member

        cid = data["id"]
        name, args = self._calls[cid]
        if (event, cid) in self._fired:
            raise ValueError("重复调用工具钩子")
        self._fired.add((event, cid))
        routing = {}
        if event == "PreToolUse":
            if cid in self._invalid:
                return {"blocked": self._invalid[cid]}
            if self._client and self._client._has_pending_interject():
                self._blocked.add(cid)
                return {"blocked": "用户已插话，未执行本次调用"}
            try:
                routing = self._tool_target(cid, name, args)
                name, args = self._calls[cid]
            except PermissionError as exc:
                self._blocked.add(cid)
                return {"blocked": str(exc)}
        fields = dict(
            tool_call_id=cid,
            tool_name=name,
            is_team_member=_check_team_member(getattr(self.tool_resources, "_backend", None), self.session_id),
        )
        ev = (
            PreToolUseEvent(tool_args=args, **fields)
            if event == "PreToolUse"
            else PostToolUseEvent(tool_result=data.get("content"), success=data.get("ok", False), **fields)
        )
        trigger = tool_hooks.ToolHooks(self.tool_resources).runtime_hook
        if not self._should_run_hook(ev):
            return routing
        response = trigger(
            event,
            name,
            copy.deepcopy(args),
            self.session_id,
            data,
            self._hook_output,
            usage=getattr(self._client, "_projected_usage", None),
        )
        if response.get("blocked"):
            self._blocked.add(cid)
        return {**routing, **response}

    def request_prepared(self, estimated_input, limit, *, retry=False):
        self._request_prompt = 0
        self._request_limit = limit
        if self._observation:
            self._observation.request(estimated_input, limit, retry=retry)

    def request_usage(self, usage, elapsed_ms, ttft_ms):
        if self._cancelled():
            return
        self._report_prompt(usage, self._request_limit)
        if self._observation:
            self._observation.stream_usage(usage, elapsed_ms, ttft_ms)

    def _report_prompt(self, usage, limit):
        prompt = int(usage.get("prompt_tokens") or 0)
        if prompt > 0 and prompt != self._request_prompt:
            self._request_prompt = prompt
            self.context_updated.emit(prompt, int(limit or 0), True)

    def _complete(self, messages, tools):
        if self._cancelled():
            raise InterruptedError("会话已结束")
        # 在模型投影和图片预算生效之前检查运行时交接，避免丢图后静默发送纯文本。
        if self._loop_round_count == 0 and (expected := _turn_image_count(self._messages)):
            received = _turn_image_count(messages)
            if received < expected:
                raise RuntimeError(
                    f"运行时 {self.agent_runtime.id} 仅传回 {received}/{expected} 张图片，已停止发送。"
                    "请更新或切换智能体运行时后重试。"
                )
        if self._client is None:
            from .dependencies import inference

            SessionModel = inference.SessionModel

            self._client = SessionModel(self)
        from .execution.runtime_audit import active_turn

        with active_turn.set(self._session):
            if self._failure_reason:
                raise RuntimeError(f"[tool_retry_exhausted] {self._failure_reason}")
            from .execution.inference import complete

            policy = getattr(self._session, "inference_policy", None)
            while True:
                result = complete(self, self._client, messages, tools, policy)
                if not result.get("interjected"):
                    if self._observation and not result.get("retry"):
                        self._observation.reply(result)
                    return result
                self._resume_after_interjection(messages)

    def _resume_after_interjection(self, messages):
        """在同一次服务调用中换输入。插件无需理解取消原因或自行维护重发队列。"""
        if self._cancelled():
            raise InterruptedError("会话已结束")
        client = self._client
        # 只保留已显示的正文，不发布未验收内容、半截工具参数或隐藏思考。
        # 该片段属于展示历史，不作为本次任务的模型答案重放。
        with self._lock:
            fragment = None
            if partial := self._partial:
                fragment = dict(
                    role="assistant",
                    content=partial,
                    _turn_id=self._session_events.turn_id,
                    _output_phase="process",
                    _interrupted_by_user=True,
                )
                self._current_session_messages.append(fragment)
            self._reset_preview()
            self._retry_pending = False
        # 被替换的推理没有完成一个工具轮，不占用下一轮的执行配额。
        self._loop_round_count -= 1
        self._hook("PreAssistantMessage", {})
        pending = self._pending()
        if not pending and client._has_pending_interject():
            raise RuntimeError("未能接收插话，已暂停旧计划")
        if pending:
            client.include_interjection(messages, pending)
        else:
            # 插话抢先撤回，旧连接已关闭。清掉可见残片并按原任务重新推理。
            with self._lock:
                if fragment is not None and self._current_session_messages[-1] is fragment:
                    self._current_session_messages.pop()
                self._preview_units += 1
            self.output_phase_finished.emit("retry")
        self._emit(dict(type="thinking"))

    def _pending(self):
        if self._cancelled():
            return []
        messages, self._hook_output = self._hook_output, []
        self._current_session_messages.extend(messages)
        if not self._client:
            backend = getattr(self.tool_resources, "_backend", None)
            queue = getattr(backend, "_hook_message_queue", None)
            if queue is None or queue.empty():
                return messages
            from .dependencies import inference

            SessionModel = inference.SessionModel

            self._client = SessionModel(self)
        history = self._current_session_messages
        boundary = len(history)
        self._client._live_messages = []
        self._drain_pending_hooks_before_exit(self._client, history)
        return messages + history[boundary:]

    def _model_info(self):
        from .dependencies import inference

        model_info = inference.model_info

        if self._cancelled():
            raise InterruptedError("会话已结束")
        return model_info(self._llm_config)

    def _emit_with_callback(self, signal_name, signal, *args):
        if signal_name != "tool_result_received" and not self._cancelled():
            signal.emit(*args)

    def _sandbox_verdict(self, tool_name, arguments):
        cfg = sandbox_config()
        if cfg.load_error or (cfg.get("sandbox_enabled") and not self._cwd):
            return "deny"
        if tool_name in self._native and sandbox.os_sandbox_requested(cfg):
            return "deny"
        return sandbox.sandbox_check_tool(tool_name, arguments, cfg, workdir=self._cwd)

    def _check_tool_interjection(self):
        if self._client and self._client._has_pending_interject():
            raise PermissionError("用户已插话，未执行本次调用")

    def _begin(self, call_id, name, args, native):
        self._check_tool_interjection()
        allowed = self._session_events.allowed_tools
        if allowed is not None and name not in allowed:
            raise PermissionError("本回合只读，禁止执行未授权工具")
        bound = name in self._entries or call_id in self._mcp_targets
        if self._cancelled() or not bound or native != (name in self._native):
            raise PermissionError("工具未绑定到本会话")
        with self._lock:
            if not call_id or call_id in self._started or self._calls.get(call_id) != (name, args):
                raise PermissionError("重复调用或调用参数不匹配")
            self._started.add(call_id)
            self._progress.start(call_id)
        entry = self._entries.get(name)
        if tools_registry().get(name) is not entry:
            raise PermissionError("工具已更新，等待下次请求重新绑定")
        if call_id in self._blocked:
            raise PermissionError("本轮只读或 PreToolUse 已阻止调用")
        if (strategy := self.__dict__.get("_runtime_strategy")) and not strategy.correction_allowed(name, args, entry):
            raise PermissionError("本次核验只允许检查已授权的目标")
        if native:
            self.tool_resources.guard_native_tool(name, args)
            if strategy and not strategy.guard(name, args):
                raise PermissionError("相同参数上次修改失败，请先重新读取目标。")
            evidence = self._session_events.evidence
            if evidence and evidence.blocked(entry.source, name, args, call_id):
                raise PermissionError("该请求已执行但结果未确认，已跳过重复操作。")
        if native and name in ("write", "edit", "multi_edit"):
            path = args.get("path") or args.get("file_path")
            if not isinstance(path, str) or not path:
                raise PermissionError("缺少文件路径")
            sandbox.check_restricted_write(self._cwd, self._cwd / Path(os.path.expandvars(path)).expanduser())
        if not native and entry and hasattr(entry, "parameters_for_call"):
            missing = [k for k in entry.parameters_for_call(args).get("required", ()) if k not in args]
            if missing:
                raise PermissionError(f"Missing required arguments: {missing}")
        if self.tool_start_callback:
            self.tool_start_callback(call_id, name, args, self._session_events.turn_id)
        else:
            self.tool_call_started.emit(call_id, name, args, self._session_events.turn_id)
        errors = []
        try:
            if self._observation:
                self._observation.permission()
            permitted = self._check_permission(name, args, call_id, self._session_events.turn_id, errors, nested=True)
        finally:
            self._progress.mark(call_id, "perm")
        self._check_tool_interjection()
        if not permitted:
            raise InterruptedError("已中止")
        if errors:
            raise PermissionError(errors[-1]["content"])
        if self._cancelled() or tools_registry().get(name) is not entry:
            raise PermissionError("授权已失效")
        batch = self._read_batch
        if native and batch and call_id in batch.calls:
            ctx = dict(
                session_id=self.session_id,
                workdir=self._cwd,
                denied_tools=self.tool_resources._denied_tools_for_call(None, self.session_id),
            )
            if not batch.matches(entry, ctx, call_id, args):
                raise PermissionError("预读目标已变更")
        if native:
            if audit := self._runtime_audit():
                from .execution.runtime_audit import scope

                audit.consume(call_id, name, scope(self, args, name))
            self._backup_delete_targets(args)

    def _authorize(self, call_id, name, args):
        try:
            self._begin(call_id, name, args, True)
            context = {}
            if self._read_batch and call_id in self._read_batch.calls:
                context["explicit_symbol_limit"] = self._read_batch.symbol_limit
            context.update(self._strategy_context(call_id, name, args))
            # 原生工具不经过 bind_python，授权后为本次提交绑定相同的版本事务。
            if self.session_id and name in ("write", "edit", "multi_edit"):
                path = args.get("path") or args["file_path"]
                target = self._cwd / Path(os.path.expandvars(path)).expanduser()
                context["edit_history"] = self.tool_resources.native_edit_history(
                    self.session_id, call_id, name, target
                )
            self._check_tool_interjection()
            return {"ok": True, "context": context}
        except Exception as exc:
            return {"ok": False, "content": str(exc)}

    def _invoke(self, call_id, name, args):
        try:
            self._begin(call_id, name, args, False)
            if name == "question":
                with self._permission_serializer:
                    self._check_tool_interjection()
                    return {"ok": True, "content": self._nested_question(call_id, args, float("inf"))}
            result, value, ok = self._call_external(name, args, call_id, expected=self._mcp_targets.get(call_id))
            if result is not None:
                self._results[call_id] = result
            return {"ok": bool(ok), "content": value or "", "end_turn": bool(getattr(result, "end_turn", False))}
        except Exception as exc:
            return {"ok": False, "content": str(exc)}

    def display_snapshot(self):
        """在同一个锁内取得历史、当前片段和已计入预览的输出进度，避免跨工具轮拼接。"""
        with self._lock:
            messages = list(self._current_session_messages)
            # 未配齐的并行批次只投影到界面。模型历史仍由整批 ingest 一次性提交。
            if (self._calls or self._batch) and messages and messages[-1].get("tool_calls"):
                for cid in self._current_tool_calls:
                    if cid in self._batch:
                        row = self._batch[cid]
                        # 省去原始对象和附件，避免未压缩的二进制对象进入前端快照。
                        fields = ("role", "tool_call_id", "name", "arguments", "content", "success", "diff", "echarts")
                        messages.append({key: row[key] for key in fields if key in row})
                    elif cid in self._calls and (start := self._progress.started_at(cid)) is not None:
                        name, arguments = self._calls[cid]
                        messages.append({
                            "role": "tool_running",
                            "tool_call_id": cid,
                            "name": name,
                            "arguments": arguments,
                            "started_at": start,
                        })
            return messages, self._partial, self._get_reasoning_content(), self._preview_units

    def _reset_preview(self) -> None:
        self._preview_text = _PreviewText(self._lock)
        self._preview_reasoning = _PreviewText(self._lock)

    @property
    def _partial(self) -> str:
        return self._preview_text.snapshot()

    def _get_reasoning_content(self) -> str:
        return self._preview_reasoning.snapshot()

    def _mark_retry(self, *_):
        # 等真正有替代输出再撤掉旧片段。只拿到响应头就再次断流时，仍能保存原文。
        self._retry_pending = True

    def _checkpoint_completed_batch(self) -> None:
        """工作线程等桌面处理完整批次后再继续，不能把排入主线程队列当作已保存。"""
        messages = list(self._current_session_messages)
        if dispatch.is_owner_thread():
            self.tool_checkpoint.emit(messages)
            return
        delivered = threading.Event()
        self.tool_checkpoint.emit(messages, None, delivered.set)
        # 不能持有批次锁等待。停止时主线程也可能正在等待本轮退出。
        deadline = time.monotonic() + 15
        while not delivered.wait(0.025):
            if self._cancelled() or not self.tool_checkpoint.has_listeners():
                return
            if time.monotonic() >= deadline:
                # 宿主异常或重载丢失回执时保留原队列，不让工具线程无限挂起。
                logger.warning("等待桌面保存工具结果超时，尚未确认写入")
                return

    def _checkpoint_open_batch(self, count: int) -> None:
        """只给桌面恢复已配对的结果，原始并行批次仍由最后一个回调按整批处理。"""
        with self._lock:
            if len(self._batch) != count or not self._calls:
                return
            assistant = self._current_session_messages[-1]
            calls = [call for call in assistant.get("tool_calls", ()) if call["id"] in self._batch]
            if len(calls) != count:
                return
            batch = [self._batch[call["id"]] for call in calls]
            messages = [*self._current_session_messages[:-1], {**assistant, "tool_calls": calls}]

        def current():
            # 并发返回和主线程排队都可能让恢复副本滞后于整批或下一段正文。
            with self._lock:
                return (
                    len(self._batch) == count
                    and self._current_session_messages[-1] is assistant
                    and not self._cancelled()
                )

        try:
            from .dependencies import pipeline_api

            rows = pipeline_api.ContextPipeline().ingest_tool_results(
                batch, self._llm_config, session_id=self.session_id
            )
            if [r.get("tool_call_id") for r in rows] == [c["id"] for c in calls] and current():
                self.tool_checkpoint.emit([*messages, *rows], current)
        except Exception:
            # 扩展失败不能打断实际工具执行。收齐后按原流程对完整批次执行入库策略。
            logger.exception("并行工具结果的临时恢复副本保存失败")

    def _emit(self, event):
        if self._cancelled():
            return
        self.last_active = time.monotonic()
        kind = event["type"]
        text = event.get("text", "")
        if kind == "partial":
            # 失败收尾补齐 sink 尚未发出的尾段；不要再次追加已显示的前缀。
            partial = self._partial
            if partial.startswith(text):
                return  # 旧快照既不重复拼接，也不消耗等待中的重试标记。
            if partial and text.startswith(partial):
                text = text[len(partial) :]
                self._retry_pending = False
            kind = "delta"
        if self._retry_pending and (kind == "assistant" or (text and kind in ("delta", "reasoning"))):
            self._retry_pending = False
            # 插话会确认原来的半截正文，不属于重试的新输出。
            if kind != "assistant" or event.get("calls") or text != self._partial:
                with self._lock:
                    self._reset_preview()
                    self._preview_units += 1
                self.output_phase_finished.emit("retry")
        if kind == "thinking":
            self.thinking_started.emit()
        elif kind == "reasoning":
            with self._lock:
                self._preview_reasoning.append(text)
                self._preview_units += len(text)
            self.reasoning_content_received.emit(text)
        elif kind == "delta":
            with self._lock:
                self._preview_text.append(text)
                self._preview_units += len(text)
            self.content_received.emit(text)
        elif kind == "assistant":
            calls = []
            for item in event.get("calls", []):
                cid, name, args = item["id"], item["name"], item["arguments"]
                if not cid or cid in self._calls or cid in self._started or not isinstance(args, dict):
                    raise ValueError("无效工具调用")
                self._calls[cid] = (name, copy.deepcopy(args))
                calls.append(
                    {
                        "id": cid,
                        "type": "function",
                        "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
                    }
                )
            self._current_tool_calls = {call["id"]: call for call in calls}
            review = self._session_events.review
            if review and review.readback:
                registry = tools_registry()
                for call in calls:
                    entry = registry.get(registry.resolve_forwarded_call(call)["function"]["name"])
                    if not entry or entry.danger != "safe" or entry.metadata.get("nested_tools"):
                        self._blocked.update(self._current_tool_calls)
                        break
            msg = {"role": "assistant", "content": text or self._partial, "_turn_id": self._session_events.turn_id}
            if event.get("activity"):
                msg["_context_activity"] = event["activity"]
            reasoning = event.get("reasoning")
            if not reasoning and self.tool_checkpoint.has_listeners():
                # 部分运行时在流式阶段发过思考，结束事件不再重复携带。
                reasoning = self._get_reasoning_content()
            if reasoning:
                msg["reasoning_content"] = reasoning
            msg["_output_phase"] = "stop_continuation" if self._continuation else ("process" if calls else "final")
            if calls:
                msg["tool_calls"] = calls
                self._session_events.had_tools = True
            if self._observation:
                event = dict(event)
                self._observation.assistant(event)
            if usage := event.get("usage"):
                self._last_usage = usage
                msg["token_usage"] = {
                    "input": usage.get("prompt_tokens", 0),
                    "output": usage.get("completion_tokens", 0),
                    "total": usage.get("total_tokens", 0),
                }
                # 有些运行时用全零的 usage 表示未上报，不能把它当权威值清空圆环。
                self._report_prompt(usage, event.get("limit"))
                self._request_prompt = 0
                self._session_events.emit("usage", usage=usage)
            if turn_cost := event.get("turn_cost"):
                msg.setdefault("token_usage", {})["turn_cost"] = turn_cost
            if limit := event.get("limit"):
                msg.setdefault("token_usage", {})["limit"] = limit
            for key in ("estimated_input", "estimated_output"):
                if estimate := event.get(key):
                    msg.setdefault("token_usage", {})[key] = estimate
            emit_full = bool(text and not self._preview_text)
            if emit_full:
                self.content_received.emit(text)
            if self._client:
                self._client.attach_response_metadata(msg)
            with self._lock:
                self._current_session_messages.append(msg)
                self._reset_preview()
                self._preview_units += 1 + (len(text) if emit_full else 0)
            if audit := self._runtime_audit():
                from .execution.runtime_audit import fingerprint, project

                displayed = [msg]
                project(audit, "ui", displayed, displayed, policy=msg["_output_phase"])
                if not calls and msg["content"]:
                    audit.answer(fingerprint(msg["content"]))
            self._answer = msg["content"]
            self.output_phase_finished.emit(msg["_output_phase"])
        elif kind == "result":
            cid = event["id"]
            name, args = self._calls[cid]
            self._mcp_targets.pop(cid, None)
            ok = event.get("ok", False)
            raw = self._results.pop(cid, None)
            self._progress.mark(cid, "exec")
            if meta := event.get("details"):
                raw = tools_results.ToolResult(
                    success=ok,
                    error="" if ok else text,
                    content=text,
                    **{k: meta[k] for k in ("diff", "image_data", "data", "artifacts") if k in meta},
                )
            if name in self._native and cid in self._started:
                receipt = raw or tools_results.ToolResult(success=ok, content=text, error="" if ok else text)
                if strategy := getattr(self, "_runtime_strategy", None):
                    strategy.capture(cid, name, args, receipt)
                if evidence := self._session_events.evidence:
                    evidence.capture(cid, self._entries[name], args, receipt, self._cwd)
            if self._client:
                row = self._client._build_result_dict(cid, name, args, text, ok, self._session_events.turn_id, raw)
            else:
                row = dict(
                    role="tool",
                    name=name,
                    tool_call_id=cid,
                    content=text,
                    success=ok,
                    round_id=self._session_events.turn_id,
                )
                for key in ("diff", "image_data", "artifacts"):
                    if value := getattr(raw, key, None):
                        row[key] = value
            if (audit := self._runtime_audit()) and name != "question":
                from .execution.runtime_audit import result

                result(audit, cid, name, ok, text, getattr(raw, "content", None), row.get("artifacts"))
            with self._lock:
                row["trace_phases"] = self._progress.finish(cid)
                self._calls.pop(cid)
                self._batch[cid] = row
                # 在锁内确定唯一的收尾者，避免并发结果在观测回调后重复提交整批。
                batch_ready = not self._calls
                completed = len(self._batch)
            if self._observation:
                self._observation.result(ok)
            if batch_ready:
                # 卡片按完成时间刷新，持久化、审计投影与下一轮推理按模型原始顺序配对。
                batch = [self._batch[key] for key in self._current_tool_calls]
                events = self._session_events
                for observer in (events.evidence, events.review):
                    if observer:
                        observer.observe(batch)
                from .dependencies import pipeline_api

                ContextPipeline = pipeline_api.ContextPipeline

                from .execution.runtime_audit import active_turn, project

                with active_turn.set(self._session):
                    rows = ContextPipeline().ingest_tool_results(
                        batch, self._llm_config, session_id=self.session_id
                    )
                if audit := self._runtime_audit():
                    project(audit, "ingest", batch, rows, policy="tool_results")
                with self._lock:
                    self._current_session_messages.extend(rows)
                    self._batch.clear()
                if self.options.get("checkpoint_tools"):
                    # 工具结果已按原调用顺序配齐，不能让恢复后的历史出现悬空调用。
                    self.finished_with_messages.emit(list(self._current_session_messages))
                elif self.tool_checkpoint.has_listeners():
                    # 桌面只交给执行端保存，不能把工具中间步骤广播为整轮结束。
                    self._checkpoint_completed_batch()
                self.tool_messages.update((row["tool_call_id"], row) for row in rows)
                if self._client:
                    self._client.observe_results(batch)
                self._progress.record(batch)
                self._failure_reason = self._progress.failure_limit(batch)
            elif not self.options.get("checkpoint_tools") and self.tool_checkpoint.has_listeners():
                self._checkpoint_open_batch(completed)
            self.tool_result_received.emit(
                cid,
                name,
                args,
                raw if raw is not None else tools_results.ToolResult(success=ok, content=text, error="" if ok else text),
            )

    def _close(self, error=""):
        with self._lock:
            if self._closed.is_set():
                return
            self._closed.set()
            if self._interjections:
                self._interjections.close()
        try:
            if not error and not self._is_cancelled and (release := getattr(self._client, "release_transport", None)):
                release()
            if close_transport := getattr(self._client, "close_transport", None):
                close_transport()
            if self._observation:
                self._observation.finish("cancelled" if self._is_cancelled else "failed" if error else "completed")
            if self._turn_snapshot:
                store, before = self._turn_snapshot
                self._turn_snapshot = None
                try:
                    store.finish(before, self.session_id)
                except Exception:
                    logger.exception("回合快照保存失败")
            if self._is_cancelled:
                from .dependencies import model_exchange_api

                ModelExchange = model_exchange_api.ModelExchange

                ModelExchange._reclaim_pending_interjects_on_exit(self)
            if self._session_events:
                self._session_events.emit("abort" if self._is_cancelled else "finish", error=error or None)
            if not self._is_cancelled:
                self.finished_with_messages.emit(self.get_interrupted_messages())
                if error:
                    self.error_occurred.emit(error)
                else:
                    self.finished_with_content.emit(self._answer)
        finally:
            self.finished.emit()

    def context_preview(self):
        """只读预览。未配齐的并行工具批次不能用中断占位补齐，也不提前写入历史。"""
        with self._lock:
            if self._cancelled():
                return None
            messages = self._current_session_messages
            end = len(messages)
            if (self._calls or self._batch) and end and messages[-1].get("tool_calls"):
                end -= 1
            history = messages[:end] if end > self._initial_message_count else None
            partial = None
            if self._preview_text or self._preview_reasoning:
                partial = dict(role="assistant", content=self._partial, reasoning_content=self._get_reasoning_content())
            return history, partial

    def get_interrupted_messages(self):
        with self._lock:
            messages = list(self._current_session_messages)
            partial = self._partial
            if self.tool_checkpoint.has_listeners() and (reasoning := self._get_reasoning_content()):
                # 桌面中断收尾也会覆盖本版的流式片段。单独保留思考，不能把它拼进正文。
                messages.append(dict(role="assistant", content=partial, reasoning_content=reasoning, _partial=True))
            elif partial:
                messages.append(dict(role="assistant", content=partial))
            if self._calls or self._batch:
                for cid in self._current_tool_calls:
                    if cid in self._batch:
                        messages.append(self._batch[cid])
                    elif cid in self._calls:
                        name, _ = self._calls[cid]
                        messages.append(dict(role="tool", name=name, tool_call_id=cid, content="已中止", success=False))
        return messages

    @property
    def pending_delivery_chars(self):
        return self._client.pending_delivery_chars if self._client else 0

    def get_cache_stats(self):
        return self._client.get_cache_stats() if self._client else {}

    def _cancelled(self):
        return self._is_cancelled or self._closed.is_set()

    def _lifetime_expired(self):
        return self._cancelled()

    def cancel(self):
        self._is_cancelled = self._tool_execution_cancelled = True
        self._answer_event.set()
        for request in self._approval_broker.pending():
            self._approval_broker.cancel(request.request_id)
        if self._client:
            self._client.cancel()
        if self._session:
            self._session.interrupt()

    requestInterruption = cancel

    def isRunning(self):
        return not self._closed.is_set()

    def wait(self, timeout_ms=None):
        return self._closed.wait(None if timeout_ms is None else timeout_ms / 1000)

    def cleanup(self):
        if self._session:
            self._session.dispose()
            self._session = None
        if self._client:
            self._client.cleanup()
            self._client = None
        self._llm_config = {}
        self._messages = []
        self._entries.clear()
        self._mcp_targets.clear()
