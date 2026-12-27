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
from .hooks import HookContext, HookDecision, HookDispatch, HookEventName, HookRegistry
from .models import AssistantResponse, Message, ModelRequest, RunResult, RunStatus, ToolCall, ToolResult
from .ports import (
    BoundTurnPort,
    ContextPort,
    ModelPort,
    PermissionDecision,
    ApprovalPort,
    PermissionPort,
    ToolPort,
    ToolRegistry,
    TranscriptStore,
    resolve,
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
        bound_turn: BoundTurnPort | None = None,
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
        if bound_turn is not None and (bound_turn is not model or tools is not None):
            raise ValueError("a bound turn must own the model and its tool batch")
        self.bound_turn = bound_turn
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
        if not request_messages and self.bound_turn is None and not bool((metadata or {}).get("continue_existing")):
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
                if self.bound_turn is not None and not timeout:
                    result = RunResult(run_id, RunStatus.TIMED_OUT, error="provider timed out")
                    await self._emit(on_event, EventType.RUN_FAILED, session, run_id, {"error": result.error})
                    raise
                cancel_event.set()
                result = RunResult(run_id, RunStatus.TIMED_OUT, error=f"run timed out after {timeout}s", messages=list(session.messages))
                await self._emit(on_event, EventType.RUN_FAILED, session, run_id, {"status": result.status.value, "error": result.error})
            except asyncio.CancelledError:
                cancel_event.set()
                result = RunResult(run_id, RunStatus.CANCELLED, error="run cancelled", messages=list(session.messages))
                if self.bound_turn is None:
                    await self._emit(on_event, EventType.RUN_CANCELLED, session, run_id, {})
            except Exception as exc:
                if self.bound_turn is not None:
                    # Preserve the original provider exception for the host's partial-save and retry handling.
                    result = RunResult(run_id, RunStatus.FAILED, error=str(exc))
                    await self._emit(on_event, EventType.RUN_FAILED, session, run_id, {"error": result.error})
                    raise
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
            if self.bound_turn is not None and result.status is RunStatus.CANCELLED:
                await self._emit(on_event, EventType.RUN_CANCELLED, session, run_id, {})
            elif self.bound_turn is not None and self.bound_turn.failure:
                await self._emit(on_event, EventType.RUN_FAILED, session, run_id, {"error": result.error})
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
        bound = self.bound_turn
        while steps < self.max_steps:
            if cancel_event.is_set() or (bound is not None and bound.cancelled):
                return RunResult(run_id, RunStatus.CANCELLED, steps=steps, messages=list(session.messages), usage=usage, audits=audits)
            if bound is not None:
                # The host projects its live transcript once, including interjections, vision and tool schemas.
                request = ModelRequest(messages=[], tools=[], metadata=metadata)
            else:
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
            if bound is not None:
                # Keep the original batch opaque. Re-parsing or replaying it would lose provider
                # signatures, partial JSON, the permission target and parallel read ordering.
                steps += 1
                action = response.metadata["action"]
                if action == "retry":
                    continue
                if action == "done":
                    return self._bound_result(run_id, bound, steps, usage, audits)
                audit = {"stage": "send", "context_tokens": response.metadata["context_tokens"], "step": steps}
                audits.append(audit)
                await self._emit(on_event, EventType.CONTEXT_PROJECTED, session, run_id, audit)
                calls = response.tool_calls
                await self._emit(on_event, EventType.ASSISTANT_COMPLETED, session, run_id,
                                 {"step": steps, "tool_calls": len(calls)})
                if action == "tools":
                    batch = {"step": steps, "calls": [(call.id, call.name) for call in calls]}
                    await self._emit(on_event, EventType.TOOL_STARTED, session, run_id, batch)
                    resume = await resolve(bound.execute_tools())
                    await self._emit(on_event, EventType.TOOL_COMPLETED, session, run_id, batch)
                elif action == "answer":
                    resume = await resolve(bound.finish())
                else:
                    raise ValueError(f"unknown bound turn action {action!r}")
                if not resume:
                    return self._bound_result(run_id, bound, steps, usage, audits)
                continue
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

    @staticmethod
    def _bound_result(run_id, bound: BoundTurnPort, steps, usage, audits) -> RunResult:
        status = RunStatus.COMPLETED
        if bound.cancelled:
            status = RunStatus.CANCELLED
        elif bound.failure:
            status = RunStatus.TIMED_OUT if bound.failure == "timeout" else RunStatus.FAILED
        return RunResult(run_id, status, error=bound.failure or None, steps=steps, usage=usage, audits=audits)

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
        if not calls:
            return []
        parallel = all(
            (tool := self.tools.get(call.name)) is not None and tool.execution_mode == "parallel"
            for call in calls
        )
        if parallel:
            return list(await asyncio.gather(*(self._execute_one(session, run_id, call, metadata, cancel_event, on_event, parent_run_id, step) for call in calls)))
        results: list[ToolResult] = []
        for call in calls:
            if cancel_event.is_set():
                break
            results.append(await self._execute_one(session, run_id, call, metadata, cancel_event, on_event, parent_run_id, step))
        return results

    async def _execute_one(self, session: AgentSession, run_id: str, call: ToolCall, metadata: dict[str, Any], cancel_event: asyncio.Event, on_event: EventSink | None, parent_run_id: str, step: int) -> ToolResult:
        tool_dispatch = await self._dispatch_hook(
            HookEventName.BEFORE_TOOL,
            session,
            run_id,
            parent_run_id,
            step=step,
            payload={"tool_name": call.name, "arguments": call.arguments, "call_id": call.id},
        )
        if tool_dispatch.blocked:
            return ToolResult(call.id, call.name, tool_dispatch.reason, is_error=True)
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
                return ToolResult(call.id, call.name, "approval cancelled", is_error=True)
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
            return ToolResult(call.id, call.name, f"tool call {decision.value}: {call.name}", is_error=True)
        tool = self.tools.get(call.name)
        if tool is None:
            return ToolResult(call.id, call.name, f"unknown tool: {call.name}", is_error=True)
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
            value = await resolve(execute(call.arguments, metadata=metadata, cancel_event=cancel_event))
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

