"""Explicit multi-agent delegation built on top of AgentEngine."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Mapping

from .engine import AgentEngine, AgentSession
from .events import EngineEvent, EventType
from .hooks import HookContext, HookEventName, HookRegistry
from .models import RunResult, RunStatus
from .ports import resolve
from .transcript import InMemoryTranscriptStore


@dataclass(slots=True, frozen=True)
class AgentDefinition:
    id: str
    description: str = ""
    model: Any = None
    tools: Any = None
    permissions: Any = None
    context: Any = None
    max_steps: int = 16
    inherit_history: int = 0


@dataclass(slots=True, frozen=True)
class DelegationRequest:
    agent_id: str
    task: str
    parent_session_id: str = ""
    parent_run_id: str = ""
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class DelegationResult:
    delegation_id: str
    agent_id: str
    session_id: str
    result: RunResult


class AgentCoordinator:
    """Runs child agents with explicit context transfer and bounded concurrency."""

    def __init__(
        self,
        definitions: list[AgentDefinition] | None = None,
        *,
        engine_factory: Callable[[AgentDefinition], AgentEngine | Awaitable[AgentEngine]] | None = None,
        hooks: HookRegistry | None = None,
        max_concurrency: int = 4,
    ) -> None:
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be positive")
        self.definitions = {definition.id: definition for definition in definitions or []}
        self.engine_factory = engine_factory
        self.hooks = hooks or HookRegistry()
        self._semaphore = asyncio.Semaphore(max_concurrency)
        self._sessions: dict[str, AgentSession] = {}

    def register(self, definition: AgentDefinition) -> None:
        if not definition.id.strip():
            raise ValueError("agent id cannot be empty")
        self.definitions[definition.id] = definition

    async def delegate(
        self,
        request: DelegationRequest,
        *,
        parent_session: AgentSession | None = None,
        on_event: Callable[[EngineEvent], Any | Awaitable[Any]] | None = None,
    ) -> DelegationResult:
        definition = self.definitions.get(request.agent_id)
        if definition is None:
            raise ValueError(f"unknown agent definition: {request.agent_id}")
        delegation_id = uuid.uuid4().hex
        child_session_id = f"{request.parent_session_id or 'root'}/agent/{delegation_id}"
        metadata = dict(request.metadata)
        metadata.update(
            {
                "agent_id": definition.id,
                "parent_session_id": request.parent_session_id,
                "parent_run_id": request.parent_run_id,
                "delegation_id": delegation_id,
            }
        )
        await self.hooks.dispatch(
            HookContext(
                HookEventName.DELEGATION_START,
                request.parent_session_id,
                request.parent_run_id,
                definition.id,
                request.parent_run_id,
                payload={"delegation_id": delegation_id, "task": request.task},
            )
        )
        async with self._semaphore:
            engine = await self._create_engine(definition)
            session = await engine.create_session(child_session_id)
            self._sessions[child_session_id] = session
            if parent_session is not None and definition.inherit_history > 0:
                session.messages.extend(parent_session.messages[-definition.inherit_history :])
            result = await engine.run(session, user=request.task, metadata=metadata, on_event=on_event)
        await self.hooks.dispatch(
            HookContext(
                HookEventName.DELEGATION_END,
                request.parent_session_id,
                request.parent_run_id,
                definition.id,
                request.parent_run_id,
                payload={"delegation_id": delegation_id, "status": result.status.value},
            )
        )
        return DelegationResult(delegation_id, definition.id, child_session_id, result)

    async def delegate_many(
        self,
        requests: list[DelegationRequest],
        *,
        parent_session: AgentSession | None = None,
        on_event: Callable[[EngineEvent], Any | Awaitable[Any]] | None = None,
    ) -> list[DelegationResult]:
        return list(await asyncio.gather(*(self.delegate(request, parent_session=parent_session, on_event=on_event) for request in requests)))

    def cancel(self, session_id: str) -> bool:
        session = self._sessions.get(session_id)
        if session is None:
            return False
        session.cancel()
        return True

    async def _create_engine(self, definition: AgentDefinition) -> AgentEngine:
        if self.engine_factory is not None:
            return await resolve(self.engine_factory(definition))
        if definition.model is None:
            raise ValueError(f"agent {definition.id!r} has no model")
        return AgentEngine(
            model=definition.model,
            tools=definition.tools,
            permissions=definition.permissions,
            context=definition.context,
            store=InMemoryTranscriptStore(),
            max_steps=definition.max_steps,
        )

