"""Host assembly for desktop, gateway and CLI integrations.

The host owns adapters and lifecycle. ``AgentEngine`` remains headless and is
the only execution owner. There is no Qt worker or provider-specific loop here.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from .approval import ApprovalBroker
from .capabilities import CapabilityLease, LeasePermission
from .context import ContextPipeline
from .coordinator import AgentCoordinator
from .engine import AgentEngine, AgentSession
from .evidence import EvidenceGraph
from .hooks import HookRegistry
from .models import Message, RunResult
from .events import EngineEvent
from .ports import ContextPort, ModelPort, PermissionPort, ToolPort
from .transcript import JsonlTranscriptStore


@dataclass(slots=True)
class HostConfig:
    transcript_root: str | Path
    agent_id: str = "drifox"
    max_steps: int = 32


class FoxRuntimeHost:
    """One host facade shared by the DriFox UI, gateway and command line."""

    def __init__(
        self,
        *,
        config: HostConfig,
        model: ModelPort,
        tools: ToolPort,
        permissions: PermissionPort | None = None,
        context: ContextPort | None = None,
        hooks: HookRegistry | None = None,
        approvals: ApprovalBroker | None = None,
    ) -> None:
        self.config = config
        self.hooks = hooks or HookRegistry()
        self.approvals = approvals
        self.evidence = EvidenceGraph()
        self.store = JsonlTranscriptStore(config.transcript_root)
        self.engine = AgentEngine(
            model=model,
            tools=tools,
            permissions=permissions,
            context=context or ContextPipeline(),
            store=self.store,
            hooks=self.hooks,
            approvals=approvals,
            agent_id=config.agent_id,
            max_steps=config.max_steps,
        )
        self.coordinator = AgentCoordinator(engine_factory=self._engine_for_child, hooks=self.hooks)
        self._sessions: dict[str, AgentSession] = {}

    async def open(self, session_id: str) -> AgentSession:
        session = await self.engine.create_session(session_id)
        self._sessions[session_id] = session
        return session

    async def run(
        self,
        session_id: str,
        *,
        user: str | None = None,
        messages: list[Message] | None = None,
        metadata: Mapping[str, Any] | None = None,
        timeout: float | None = None,
        on_event: Any | None = None,
    ) -> RunResult:
        session = self._sessions.get(session_id) or await self.open(session_id)
        run_metadata = dict(metadata or {})
        run_metadata.update({"session_id": session_id, "agent_id": self.config.agent_id})

        async def sink(event: EngineEvent) -> None:
            node = self.evidence.add(
                event.type.value,
                dict(event.data),
                run_id=event.run_id,
                metadata={"sequence": event.sequence, "agent_id": event.agent_id},
            )
            if event.type.value == "assistant_completed":
                previous = session.metadata.get("last_evidence_node")
                if previous:
                    self.evidence.link(previous, node, relation="produced", run_id=event.run_id)
                session.metadata["last_evidence_node"] = node.node_id
            if on_event is not None:
                value = on_event(event)
                if hasattr(value, "__await__"):
                    await value

        result = await self.engine.run(
            session, user=user, messages=messages, metadata=run_metadata, timeout=timeout, on_event=sink
        )
        self.evidence.add("run", result.run_id, run_id=result.run_id, metadata={"status": result.status.value})
        return result

    def cancel(self, session_id: str) -> bool:
        session = self._sessions.get(session_id)
        if session is None:
            return False
        session.cancel()
        return True

    def issue_lease(self, *, agent_id: str, run_id: str, tools: set[str], ttl: float | None = None) -> CapabilityLease:
        return CapabilityLease.issue(agent_id=agent_id, run_id=run_id, tools=tools, ttl=ttl)

    def permission_for_lease(self, lease: CapabilityLease, delegate: PermissionPort | None = None) -> LeasePermission:
        return LeasePermission(lease, delegate or self.engine.permissions)

    async def _engine_for_child(self, definition):
        return AgentEngine(
            model=definition.model or self.engine.model,
            tools=definition.tools or self.engine.tools,
            permissions=definition.permissions or self.engine.permissions,
            context=definition.context or self.engine.context,
            store=self.store,
            hooks=self.hooks,
            agent_id=definition.id,
            max_steps=definition.max_steps,
            approvals=self.approvals,
        )


class DriFoxHost(FoxRuntimeHost):
    """Named integration point for DriFox. Adapters are injected by the app."""

    @classmethod
    def from_adapters(
        cls,
        *,
        config: HostConfig,
        model: ModelPort,
        tools: ToolPort,
        context: ContextPort | None = None,
        permissions: PermissionPort | None = None,
        hooks: HookRegistry | None = None,
        approvals: ApprovalBroker | None = None,
    ) -> "DriFoxHost":
        return cls(
            config=config,
            model=model,
            tools=tools,
            context=context,
            permissions=permissions,
            hooks=hooks,
            approvals=approvals,
        )
