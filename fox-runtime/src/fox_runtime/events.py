"""Structured, host-neutral runtime events."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Mapping


class EventType(StrEnum):
    RUN_STARTED = "run_started"
    MODEL_STARTED = "model_started"
    ASSISTANT_DELTA = "assistant_delta"
    ASSISTANT_COMPLETED = "assistant_completed"
    TOOL_STARTED = "tool_started"
    TOOL_COMPLETED = "tool_completed"
    PERMISSION_REQUESTED = "permission_requested"
    PERMISSION_RESOLVED = "permission_resolved"
    CONTEXT_PROJECTED = "context_projected"
    RUN_COMPLETED = "run_completed"
    RUN_FAILED = "run_failed"
    RUN_CANCELLED = "run_cancelled"
    DELEGATION_STARTED = "delegation_started"
    DELEGATION_COMPLETED = "delegation_completed"


@dataclass(slots=True, frozen=True)
class EngineEvent:
    type: EventType
    session_id: str
    run_id: str
    sequence: int
    data: Mapping[str, Any] = field(default_factory=dict)
    parent_run_id: str = ""
    agent_id: str = ""

