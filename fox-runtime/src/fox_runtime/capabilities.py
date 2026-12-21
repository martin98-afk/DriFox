"""Capability leases for bounded, auditable tool access."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Mapping


@dataclass(slots=True, frozen=True)
class CapabilityLease:
    """A short-lived grant scoped to one agent run and a fixed tool set."""

    lease_id: str
    agent_id: str
    run_id: str
    tools: frozenset[str]
    expires_at: float | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)

    @classmethod
    def issue(
        cls,
        *,
        agent_id: str,
        run_id: str,
        tools: set[str] | frozenset[str],
        ttl: float | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> "CapabilityLease":
        if ttl is not None and ttl <= 0:
            raise ValueError("ttl must be positive")
        return cls(
            lease_id=uuid.uuid4().hex,
            agent_id=agent_id,
            run_id=run_id,
            tools=frozenset(tools),
            expires_at=time.time() + ttl if ttl is not None else None,
            metadata=dict(metadata or {}),
        )

    def allows(self, tool_name: str, *, agent_id: str, run_id: str, now: float | None = None) -> bool:
        if self.agent_id != agent_id or self.run_id != run_id or tool_name not in self.tools:
            return False
        return self.expires_at is None or (now if now is not None else time.time()) < self.expires_at


class LeasePermission:
    """Permission port that enforces a lease before delegating to a host policy."""

    def __init__(self, lease: CapabilityLease, delegate: Any | None = None) -> None:
        self.lease = lease
        self.delegate = delegate

    def decide(self, tool_name: str, arguments: Mapping[str, Any], *, metadata: Mapping[str, Any]):
        from .ports import PermissionDecision, resolve

        if not self.lease.allows(
            tool_name,
            agent_id=str(metadata.get("agent_id", "")),
            run_id=str(metadata.get("run_id", "")),
        ):
            return PermissionDecision.DENY
        if self.delegate is None:
            return PermissionDecision.ALLOW
        return resolve(self.delegate.decide(tool_name, arguments, metadata=metadata))
