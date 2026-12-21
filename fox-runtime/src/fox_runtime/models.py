"""Serializable data objects shared by the runtime ports."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Mapping


JsonObject = dict[str, Any]


@dataclass(slots=True)
class Message:
    role: str
    content: Any = ""
    name: str | None = None
    tool_call_id: str | None = None
    tool_calls: list["ToolCall"] = field(default_factory=list)
    metadata: JsonObject = field(default_factory=dict)

    def to_dict(self) -> JsonObject:
        value: JsonObject = {"role": self.role, "content": self.content}
        if self.name:
            value["name"] = self.name
        if self.tool_call_id:
            value["tool_call_id"] = self.tool_call_id
        if self.tool_calls:
            value["tool_calls"] = [call.to_dict() for call in self.tool_calls]
        if self.metadata:
            value["metadata"] = dict(self.metadata)
        return value

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "Message":
        calls = value.get("tool_calls") or []
        return cls(
            role=str(value.get("role", "")),
            content=value.get("content", ""),
            name=value.get("name"),
            tool_call_id=value.get("tool_call_id"),
            tool_calls=[ToolCall.from_dict(item) for item in calls if isinstance(item, Mapping)],
            metadata=dict(value.get("metadata") or {}),
        )


@dataclass(slots=True)
class ToolCall:
    id: str
    name: str
    arguments: JsonObject = field(default_factory=dict)

    def to_dict(self) -> JsonObject:
        return {"id": self.id, "name": self.name, "arguments": dict(self.arguments)}

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "ToolCall":
        return cls(
            id=str(value.get("id", "")),
            name=str(value.get("name", "")),
            arguments=dict(value.get("arguments") or {}),
        )


@dataclass(slots=True)
class ToolResult:
    call_id: str
    name: str
    content: Any = ""
    is_error: bool = False
    metadata: JsonObject = field(default_factory=dict)

    def to_message(self) -> Message:
        return Message(
            role="tool",
            content=self.content,
            name=self.name,
            tool_call_id=self.call_id,
            metadata={"is_error": self.is_error, **self.metadata},
        )


@dataclass(slots=True)
class ModelRequest:
    messages: list[Message]
    tools: list[JsonObject]
    metadata: JsonObject = field(default_factory=dict)


@dataclass(slots=True)
class AssistantResponse:
    content: Any = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: JsonObject = field(default_factory=dict)
    metadata: JsonObject = field(default_factory=dict)


class RunStatus(StrEnum):
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"
    MAX_STEPS = "max_steps"
    BLOCKED = "blocked"


@dataclass(slots=True)
class RunResult:
    run_id: str
    status: RunStatus
    text: str = ""
    error: str | None = None
    steps: int = 0
    messages: list[Message] = field(default_factory=list)
    usage: JsonObject = field(default_factory=dict)
    audits: list[JsonObject] = field(default_factory=list)
    diagnostics: list[JsonObject] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status is RunStatus.COMPLETED

