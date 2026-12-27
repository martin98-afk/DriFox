"""Host-provided ports used by the headless runtime."""

from __future__ import annotations

import inspect
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Awaitable, Callable, Mapping, Protocol, runtime_checkable

from .models import AssistantResponse, JsonObject, Message, ModelRequest, ToolCall, ToolResult
from .context_audit import ContextProjection


MaybeAwaitable = Any | Awaitable[Any]


async def resolve(value: MaybeAwaitable) -> Any:
    """Accept sync and async host implementations without two runtime paths."""
    if inspect.isawaitable(value):
        return await value
    return value


@runtime_checkable
class ModelPort(Protocol):
    async def complete(self, request: ModelRequest, *, cancel_event: Any) -> AssistantResponse: ...


class BoundTurnPort(ModelPort, Protocol):
    """The host binds one request, its approved tool batch and its durable conversation."""

    @property
    def cancelled(self) -> bool: ...

    @property
    def failure(self) -> str: ...

    def execute_tools(self) -> MaybeAwaitable: ...

    def finish(self) -> MaybeAwaitable: ...


class PermissionDecision(StrEnum):
    ALLOW = "allow"
    DENY = "deny"
    ASK = "ask"


@runtime_checkable
class PermissionPort(Protocol):
    def decide(self, tool_name: str, arguments: Mapping[str, Any], *, metadata: Mapping[str, Any]) -> MaybeAwaitable: ...


@runtime_checkable
class ApprovalPort(Protocol):
    async def request(self, request: Any) -> PermissionDecision: ...


@dataclass(slots=True)
class ToolSpec:
    name: str
    description: str
    parameters: JsonObject = field(default_factory=lambda: {"type": "object"})
    execute: Callable[..., MaybeAwaitable] | None = None
    danger: str = "low"
    execution_mode: str = "sequential"
    source: str = "builtin"

    def schema(self) -> JsonObject:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": dict(self.parameters),
            },
        }


@runtime_checkable
class ToolPort(Protocol):
    def list(self) -> list[ToolSpec]: ...
    def get(self, name: str) -> ToolSpec | None: ...


class ToolRegistry:
    """Small in-memory registry suitable for hosts and tests."""

    def __init__(self, tools: list[ToolSpec] | None = None) -> None:
        self._tools: dict[str, ToolSpec] = {}
        for tool in tools or []:
            self.register(tool)

    def register(self, tool: ToolSpec) -> None:
        if not tool.name.strip():
            raise ValueError("tool name cannot be empty")
        if tool.execute is None:
            raise ValueError(f"tool {tool.name!r} has no executor")
        self._tools[tool.name] = tool

    def list(self) -> list[ToolSpec]:
        return list(self._tools.values())

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def remove_source(self, source: str) -> int:
        before = len(self._tools)
        self._tools = {name: tool for name, tool in self._tools.items() if tool.source != source}
        return before - len(self._tools)


@runtime_checkable
class ContextPort(Protocol):
    def project(
        self,
        messages: list[Message],
        *,
        stage: str,
        metadata: Mapping[str, Any],
    ) -> MaybeAwaitable: ...


class AuditedContextPort(ContextPort, Protocol):
    def project(
        self,
        messages: list[Message],
        *,
        stage: str,
        metadata: Mapping[str, Any],
    ) -> MaybeAwaitable: ...


@runtime_checkable
class TranscriptStore(Protocol):
    def load(self, session_id: str) -> MaybeAwaitable: ...
    def append(self, session_id: str, messages: list[Message], *, metadata: Mapping[str, Any]) -> MaybeAwaitable: ...
    def save_snapshot(self, session_id: str, messages: list[Message], *, metadata: Mapping[str, Any]) -> MaybeAwaitable: ...

