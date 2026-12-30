"""The Fox Runtime agent loop.

The loop deliberately knows nothing about Qt or a provider SDK. A model returns
assistant content and structured tool calls. The runtime applies context policy,
permission policy and tool execution, then repeats until the model returns a
plain assistant response or a terminal condition is reached.
"""

from __future__ import annotations

import asyncio
import inspect
import time
import uuid
import json
from collections.abc import Awaitable, Callable
from typing import Any, Mapping

from .events import EngineEvent, EventType
from .approval import ApprovalRequest
from .context_audit import AuditLevel, ContextProjection, HeuristicTokenizer, TokenRoute, TokenSpan, TokenizerPort, build_ledger
from .hooks import HookContext, HookDispatch, HookEventName, HookRegistry
from .models import Message, ModelRequest, RunResult, RunStatus, ToolCall, ToolResult
from .ports import (
    ContextPort,
    ModelPort,
    PermissionDecision,
    ApprovalPort,
    PermissionPort,
    ToolPort,
    ToolRegistry,
    TranscriptStore,
    resolve,
    run_sync,
)
from .transcript import InMemoryTranscriptStore


EventSink = Callable[[EngineEvent], Any | Awaitable[Any]]


class _AllowAll:
    def decide(self, tool_name: str, arguments: Mapping[str, Any], *, metadata: Mapping[str, Any]) -> PermissionDecision:
        return PermissionDecision.ALLOW


class _IdentityContext:
    def project(self, messages: list[Message], *, stage: str, metadata: Mapping[str, Any]) -> list[Message]:
        return messages


class AgentSession:
    """A recoverable transcript and its currently active run."""

    def __init__(self, session_id: str, messages: list[Message] | None = None) -> None:
        if not session_id.strip():
            raise ValueError("session_id cannot be empty")
        self.session_id = session_id
        self.messages = messages or []
        self.metadata: dict[str, Any] = {}
        self.events: list[EngineEvent] = []
        self._lock = asyncio.Lock()
        self._cancel_event: asyncio.Event | None = None

    @property
    def busy(self) -> bool:
        return self._lock.locked()

    def cancel(self) -> None:
        if self._cancel_event is not None:
            self._cancel_event.set()

    def events_since(self, sequence: int = 0) -> list[EngineEvent]:
        """Return an immutable-order copy for reconnecting subscribers."""
        return [event for event in self.events if event.sequence > sequence]


class AgentEngine:
    def __init__(
        self,
        *,
        model: ModelPort,
        tools: ToolPort | None = None,
        permissions: PermissionPort | None = None,
        context: ContextPort | None = None,
        store: TranscriptStore | None = None,
        tokenizer: TokenizerPort | None = None,
        hooks: HookRegistry | None = None,
        approvals: ApprovalPort | None = None,
        agent_id: str = "default",
        max_steps: int = 32,
    ) -> None:
        if max_steps < 1:
            raise ValueError("max_steps must be positive")
        self.model = model
        self.tools = tools or ToolRegistry()
        self.permissions = permissions or _AllowAll()
        self.context = context or _IdentityContext()
        self.store = store or InMemoryTranscriptStore()
        self.tokenizer = tokenizer or HeuristicTokenizer()
        self.hooks = hooks or HookRegistry()
        self.approvals = approvals
        self.agent_id = agent_id
        self.max_steps = max_steps

    async def create_session(self, session_id: str) -> AgentSession:
        messages = await resolve(self.store.load(session_id))
        return AgentSession(session_id, list(messages or []))

    async def run(
        self,
        session: AgentSession,
        *,
        user: str | None = None,
        messages: list[Message] | None = None,
        metadata: Mapping[str, Any] | None = None,
        timeout: float | None = None,
        on_event: EventSink | None = None,
        parent_run_id: str = "",
    ) -> RunResult:
        run_id = uuid.uuid4().hex
        request_messages = list(messages or [])
        if user is not None:
            request_messages.append(Message(role="user", content=user))
        if not request_messages and not bool((metadata or {}).get("continue_existing")):
            raise ValueError("run() requires user or messages")
        run_metadata = dict(metadata or {})
        run_metadata.update({"session_id": session.session_id, "run_id": run_id, "agent_id": self.agent_id})
        async with session._lock:
            cancel_event = asyncio.Event()
            session._cancel_event = cancel_event
            session.metadata["parent_run_id"] = parent_run_id
            started = time.monotonic()
            result = RunResult(run_id, RunStatus.FAILED, error="run did not start", messages=list(session.messages))
            await self._emit(on_event, EventType.RUN_STARTED, session, run_id, {"message_count": len(request_messages)})
            try:
                start_dispatch = await self._dispatch_hook(
                    HookEventName.RUN_START,
                    session,
                    run_id,
                    parent_run_id,
                    payload={"messages": request_messages, "metadata": run_metadata},
                )
                if start_dispatch.blocked:
                    result = RunResult(run_id, RunStatus.BLOCKED, error=start_dispatch.reason, messages=list(session.messages))
                else:
                    coroutine = self._run_locked(session, run_id, request_messages, run_metadata, cancel_event, on_event, parent_run_id)
                    result = await asyncio.wait_for(coroutine, timeout=timeout) if timeout else await coroutine
            except asyncio.TimeoutError:
                cancel_event.set()
                result = RunResult(run_id, RunStatus.TIMED_OUT, error=f"run timed out after {timeout}s", messages=list(session.messages))
                await self._emit(on_event, EventType.RUN_FAILED, session, run_id, {"status": result.status.value, "error": result.error})
            except asyncio.CancelledError:
                cancel_event.set()
                result = RunResult(run_id, RunStatus.CANCELLED, error="run cancelled", messages=list(session.messages))
            except Exception as exc:
                result = RunResult(
                    run_id,
                    RunStatus.FAILED,
                    error=str(exc),
                    messages=list(session.messages),
                )
                await self._emit(
                    on_event,
                    EventType.RUN_FAILED,
                    session,
                    run_id,
                    {"status": result.status.value, "error": result.error},
                )
            finally:
                session._cancel_event = None
                run_metadata["elapsed_ms"] = round((time.monotonic() - started) * 1000, 2)
                await resolve(self.store.save_snapshot(session.session_id, session.messages, metadata=run_metadata))
                await self._dispatch_hook(
                    HookEventName.RUN_END if result.status is RunStatus.COMPLETED else HookEventName.RUN_ERROR,
                    session,
                    run_id,
                    parent_run_id,
                    payload={"status": result.status.value, "error": result.error, "result": result},
                )
            if result.status is RunStatus.CANCELLED:
                await self._emit(on_event, EventType.RUN_CANCELLED, session, run_id, {})
            elif result.status is RunStatus.COMPLETED:
                await self._emit(on_event, EventType.RUN_COMPLETED, session, run_id, {"steps": result.steps})
            return result

    async def _run_locked(
        self,
        session: AgentSession,
        run_id: str,
        request_messages: list[Message],
        metadata: dict[str, Any],
        cancel_event: asyncio.Event,
        on_event: EventSink | None,
        parent_run_id: str,
    ) -> RunResult:
        pending = [Message.from_dict(message.to_dict()) for message in request_messages]
        await resolve(self.store.append(session.session_id, pending, metadata=metadata))
        session.messages.extend(pending)
        steps = 0
        usage: dict[str, Any] = {}
        audits: list[dict[str, Any]] = []
        while steps < self.max_steps:
            if cancel_event.is_set():
                return RunResult(run_id, RunStatus.CANCELLED, steps=steps, messages=list(session.messages), usage=usage, audits=audits)
            context_dispatch = await self._dispatch_hook(
                HookEventName.BEFORE_CONTEXT,
                session,
                run_id,
                parent_run_id,
                step=steps,
                payload={"messages": list(session.messages), "stage": "send", "metadata": metadata},
            )
            if context_dispatch.blocked:
                return RunResult(run_id, RunStatus.BLOCKED, error=context_dispatch.reason, steps=steps, messages=list(session.messages), usage=usage, audits=audits)
            context_messages = list(context_dispatch.patch.get("messages", session.messages))
            projected, ledger, step_ledgers = await self._project_context(context_messages, stage="send", metadata=metadata)
            after_context = await self._dispatch_hook(
                HookEventName.AFTER_CONTEXT,
                session,
                run_id,
                parent_run_id,
                step=steps,
                payload={"messages": projected, "stage": "send", "metadata": metadata},
            )
            if after_context.blocked:
                return RunResult(run_id, RunStatus.BLOCKED, error=after_context.reason, steps=steps, messages=list(session.messages), usage=usage, audits=audits)
            projected = list(after_context.patch.get("messages", projected))
            tool_schemas = [tool.schema() for tool in self.tools.list()]
            self._add_tool_schema_audit(ledger, tool_schemas, metadata)
            audit = ledger.to_dict()
            audit["steps"] = [step.to_dict() for step in step_ledgers]
            audits.append(audit)
            metadata["context_audit"] = audit
            await self._emit(
                on_event,
                EventType.CONTEXT_PROJECTED,
                session,
                run_id,
                {"stage": "send", "message_count": len(projected), "audit": audit},
            )
            request = ModelRequest(messages=list(projected), tools=tool_schemas, metadata=metadata)
            model_dispatch = await self._dispatch_hook(
                HookEventName.BEFORE_MODEL,
                session,
                run_id,
                parent_run_id,
                step=steps,
                payload={"request": request},
            )
            if model_dispatch.blocked:
                return RunResult(run_id, RunStatus.BLOCKED, error=model_dispatch.reason, steps=steps, messages=list(session.messages), usage=usage, audits=audits)
            request = ModelRequest(
                messages=list(model_dispatch.patch.get("messages", request.messages)),
                tools=list(model_dispatch.patch.get("tools", request.tools)),
                metadata=dict(model_dispatch.patch.get("metadata", request.metadata)),
            )
            await self._emit(on_event, EventType.MODEL_STARTED, session, run_id, {"step": steps + 1})
            response = await self.model.complete(request, cancel_event=cancel_event)
            await self._dispatch_hook(
                HookEventName.AFTER_MODEL,
                session,
                run_id,
                parent_run_id,
                step=steps,
                payload={"request": request, "response": response},
            )
            if cancel_event.is_set():
                return RunResult(run_id, RunStatus.CANCELLED, steps=steps, messages=list(session.messages), usage=usage, audits=audits)
            usage.update(response.usage)
            assistant = Message(role="assistant", content=response.content, tool_calls=list(response.tool_calls), metadata=response.metadata)
            session.messages.append(assistant)
            await resolve(self.store.append(session.session_id, [assistant], metadata=metadata))
            await self._emit(on_event, EventType.ASSISTANT_COMPLETED, session, run_id, {"step": steps + 1, "text": _text(response.content), "tool_calls": len(response.tool_calls)})
            if not response.tool_calls:
                return RunResult(run_id, RunStatus.COMPLETED, text=_text(response.content), steps=steps + 1, messages=list(session.messages), usage=usage, audits=audits)
            results = await self._execute_tools(session, run_id, response.tool_calls, metadata, cancel_event, on_event, parent_run_id, steps)
            raw_tool_messages = [result.to_message() for result in results]
            ingested, ledger, step_ledgers = await self._project_context(raw_tool_messages, stage="ingest", metadata=metadata)
            audit = ledger.to_dict()
            audit["steps"] = [step.to_dict() for step in step_ledgers]
            audits.append(audit)
            await self._emit(
                on_event,
                EventType.CONTEXT_PROJECTED,
                session,
                run_id,
                {"stage": "ingest", "message_count": len(ingested), "audit": audit},
            )
            session.messages.extend(ingested)
            await resolve(self.store.append(session.session_id, ingested, metadata=metadata))
            steps += 1
        return RunResult(run_id, RunStatus.MAX_STEPS, error=f"maximum steps reached ({self.max_steps})", steps=steps, messages=list(session.messages), usage=usage, audits=audits)

    async def _project_context(self, messages: list[Message], *, stage: str, metadata: dict[str, Any]) -> tuple[list[Message], Any, list[Any]]:
        value = await resolve(self.context.project(list(messages), stage=stage, metadata=metadata))
        if isinstance(value, ContextProjection):
            projected = list(value.messages)
            ledger = value.ledger
            step_ledgers = list(value.steps)
        else:
            projected = list(value or [])
            ledger = None
            step_ledgers = []
        if ledger is None:
            ledger = build_ledger(
                list(messages),
                projected,
                session_id=str(metadata.get("session_id", "")),
                stage=stage,
                policy_id=str(metadata.get("context_policy_id", "legacy")),
                tokenizer=self.tokenizer,
                model=str(metadata.get("model", "")),
            )
        return projected, ledger, step_ledgers

    def _add_tool_schema_audit(self, ledger: Any, tools: list[dict[str, Any]], metadata: dict[str, Any]) -> None:
        """Register tool declaration tokens as generated request input."""
        text = json.dumps(tools, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        sequence = self.tokenizer.tokenize(text, model=str(metadata.get("model", "")))
        ledger.request_tokens += sequence.count
        ledger.add_request_route(
            TokenRoute(
                route_id="request-route:tool-schema",
                stage="send",
                transformation="tool-schema",
                policy_id=str(metadata.get("context_policy_id", "runtime")),
                level=AuditLevel.EXACT if sequence.exact else AuditLevel.ESTIMATED,
                sources=(TokenSpan("generated:tool-schema", 0, sequence.count),),
                destinations=(TokenSpan("request:tools", 0, sequence.count),),
                reason="tool declarations generated by active registry",
            )
        )
        ledger.validate()

    async def _execute_tools(self, session: AgentSession, run_id: str, calls: list[ToolCall], metadata: dict[str, Any], cancel_event: asyncio.Event, on_event: EventSink | None, parent_run_id: str, step: int) -> list[ToolResult]:
        results: list[ToolResult] = []

        async def execute(call, parallel):
            return await self._execute_one(
                session, run_id, call, metadata, cancel_event, on_event, parent_run_id, step, parallel=parallel
            )

        # 只有显式要求独占的工具形成屏障。未知工具独立报错，不影响其余调用并发。
        start = 0
        while start < len(calls) and not cancel_event.is_set():
            end = start
            while end < len(calls):
                tool = self.tools.get(calls[end].name)
                if tool is not None and tool.execution_mode != "parallel":
                    break
                end += 1
            if end <= start + 1:
                results.append(await execute(calls[start], False))
                start += 1
                continue
            # 等待同批全部收尾。事件按完成时间投递，回填模型的结果按请求顺序排列。
            batch = await asyncio.gather(
                *(execute(call, True) for call in calls[start:end]), return_exceptions=True
            )
            for result in batch:
                if isinstance(result, BaseException):
                    raise result
                results.append(result)
            start = end
        return results

    async def _execute_one(self, session: AgentSession, run_id: str, call: ToolCall, metadata: dict[str, Any], cancel_event: asyncio.Event, on_event: EventSink | None, parent_run_id: str, step: int, *, parallel: bool = False) -> ToolResult:
        async def rejected(reason):
            await self._emit(
                on_event, EventType.TOOL_COMPLETED, session, run_id,
                {"tool": call.name, "call_id": call.id, "is_error": True, "content": reason,
                 "arguments": dict(call.arguments)},
            )
            return ToolResult(call.id, call.name, reason, is_error=True)

        tool_dispatch = await self._dispatch_hook(
            HookEventName.BEFORE_TOOL,
            session,
            run_id,
            parent_run_id,
            step=step,
            payload={"tool_name": call.name, "arguments": call.arguments, "call_id": call.id},
        )
        if tool_dispatch.blocked:
            return await rejected(tool_dispatch.reason)
        call = ToolCall(call.id, call.name, dict(tool_dispatch.patch.get("arguments", call.arguments)))
        decision = PermissionDecision(await resolve(self.permissions.decide(call.name, call.arguments, metadata=metadata)))
        if decision is PermissionDecision.ASK and self.approvals is not None:
            request_id = f"{run_id}:{call.id}"
            await self._emit(
                on_event,
                EventType.PERMISSION_REQUESTED,
                session,
                run_id,
                {"tool": call.name, "call_id": call.id, "request_id": request_id, "arguments": call.arguments},
            )
            approval_task = asyncio.create_task(
                self.approvals.request(ApprovalRequest(request_id, call.name, call.arguments, metadata))
            )
            cancel_task = asyncio.create_task(cancel_event.wait())
            done, pending = await asyncio.wait({approval_task, cancel_task}, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            if cancel_task in done and cancel_event.is_set():
                approval_task.cancel()
                return await rejected("approval cancelled")
            decision = approval_task.result()
            await self._emit(
                on_event,
                EventType.PERMISSION_RESOLVED,
                session,
                run_id,
                {"tool": call.name, "call_id": call.id, "request_id": request_id, "decision": decision.value},
            )
        else:
            await self._emit(
                on_event,
                EventType.PERMISSION_REQUESTED,
                session,
                run_id,
                {"tool": call.name, "call_id": call.id, "arguments": call.arguments},
            )
            await self._emit(on_event, EventType.PERMISSION_RESOLVED, session, run_id, {"tool": call.name, "call_id": call.id, "decision": decision.value})
        if decision is not PermissionDecision.ALLOW:
            return await rejected(f"tool call {decision.value}: {call.name}")
        tool = self.tools.get(call.name)
        if tool is None:
            return await rejected(f"unknown tool: {call.name}")
        await self._emit(
            on_event,
            EventType.TOOL_STARTED,
            session,
            run_id,
            {"tool": call.name, "call_id": call.id, "arguments": dict(call.arguments), "step": step},
        )
        try:
            execute = tool.execute
            if execute is None:
                return ToolResult(call.id, call.name, f"tool has no executor: {call.name}", is_error=True)
            info = {**metadata, "call_id": call.id, "parallel_batch": parallel}
            if cancel_event.is_set():
                raise InterruptedError("tool execution cancelled")
            if parallel and not inspect.iscoroutinefunction(execute):
                pending = await run_sync(info, cancel_event, execute, call.arguments, metadata=info, cancel_event=cancel_event)
            else:
                pending = execute(call.arguments, metadata=info, cancel_event=cancel_event)
            value = await resolve(pending)
            result = ToolResult(call.id, call.name, value)
        except Exception as exc:
            result = ToolResult(call.id, call.name, str(exc), is_error=True)
        await self._emit(
            on_event,
            EventType.TOOL_COMPLETED,
            session,
            run_id,
            {
                "tool": call.name,
                "call_id": call.id,
                "is_error": result.is_error,
                "content": result.content,
                "arguments": dict(call.arguments),
            },
        )
        await self._dispatch_hook(
            HookEventName.AFTER_TOOL,
            session,
            run_id,
            parent_run_id,
            step=step,
            payload={"tool_name": call.name, "arguments": call.arguments, "call_id": call.id, "result": result},
        )
        return result

    async def _dispatch_hook(self, event: HookEventName, session: AgentSession, run_id: str, parent_run_id: str, *, step: int = 0, payload: Mapping[str, Any]) -> HookDispatch:
        dispatch = await self.hooks.dispatch(
            HookContext(
                event,
                session.session_id,
                run_id,
                self.agent_id,
                parent_run_id,
                step,
                dict(payload),
                int(session.metadata.get("event_sequence", 0)),
            )
        )
        if dispatch.diagnostics:
            session.metadata.setdefault("hook_diagnostics", []).extend(
                {"source": item.source, "event": item.event.value, "message": item.message, "fatal": item.fatal}
                for item in dispatch.diagnostics
            )
        if dispatch.conflicts:
            session.metadata.setdefault("hook_conflicts", []).extend(dispatch.conflicts)
        return dispatch

    async def _emit(self, sink: EventSink | None, event_type: EventType, session: AgentSession, run_id: str, data: Mapping[str, Any]) -> None:
        sequence = int(session.metadata.get("event_sequence", 0)) + 1
        session.metadata["event_sequence"] = sequence
        event = EngineEvent(
            event_type,
            session.session_id,
            run_id,
            sequence,
            dict(data),
            parent_run_id=str(data.get("parent_run_id", session.metadata.get("parent_run_id", ""))),
            agent_id=self.agent_id,
        )
        session.events.append(event)
        if sink is not None:
            await resolve(sink(event))


def _text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(str(item.get("text", "")) for item in value if isinstance(item, Mapping))
    return str(value or "")

