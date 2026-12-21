"""Observable lifecycle middleware.

Hooks are data-plane middleware. Every registration has an owner and every
dispatch returns diagnostics and the accumulated patch. This keeps plugin
extensions compatible while making mutation and failure visible to the host.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Awaitable, Callable, Mapping

from .ports import resolve


class HookEventName(StrEnum):
    SESSION_START = "session_start"
    RUN_START = "run_start"
    BEFORE_CONTEXT = "before_context"
    AFTER_CONTEXT = "after_context"
    BEFORE_MODEL = "before_model"
    AFTER_MODEL = "after_model"
    BEFORE_TOOL = "before_tool"
    AFTER_TOOL = "after_tool"
    DELEGATION_START = "delegation_start"
    DELEGATION_END = "delegation_end"
    RUN_END = "run_end"
    RUN_ERROR = "run_error"
    RUN_CANCELLED = "run_cancelled"
    SESSION_END = "session_end"
    APPROVAL_REQUESTED = "approval_requested"
    APPROVAL_RESOLVED = "approval_resolved"


class HookDecision(StrEnum):
    CONTINUE = "continue"
    BLOCK = "block"


@dataclass(slots=True, frozen=True)
class HookContext:
    event: HookEventName
    session_id: str
    run_id: str
    agent_id: str
    parent_run_id: str = ""
    step: int = 0
    payload: Mapping[str, Any] = field(default_factory=dict)
    sequence: int = 0


@dataclass(slots=True, frozen=True)
class HookResult:
    decision: HookDecision = HookDecision.CONTINUE
    patch: Mapping[str, Any] = field(default_factory=dict)
    reason: str = ""

    @classmethod
    def block(cls, reason: str) -> "HookResult":
        return cls(decision=HookDecision.BLOCK, reason=reason)


@dataclass(slots=True, frozen=True)
class HookDiagnostic:
    source: str
    event: HookEventName
    message: str
    fatal: bool = False
    detail: Mapping[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class HookDispatch:
    blocked: bool = False
    reason: str = ""
    patch: dict[str, Any] = field(default_factory=dict)
    diagnostics: list[HookDiagnostic] = field(default_factory=list)
    applied_sources: list[str] = field(default_factory=list)
    conflicts: list[Mapping[str, Any]] = field(default_factory=list)


@dataclass(slots=True)
class _Registration:
    event: HookEventName
    handler: Callable[[HookContext], Any | Awaitable[Any]]
    source: str
    priority: int
    strict: bool
    order: int
    registration_id: str


class HookRegistry:
    def __init__(self) -> None:
        self._items: list[_Registration] = []
        self._order = 0

    def register(
        self,
        event: HookEventName | str,
        handler: Callable[[HookContext], Any | Awaitable[Any]],
        *,
        source: str = "runtime",
        priority: int = 0,
        strict: bool = False,
    ) -> str:
        if not callable(handler):
            raise TypeError("hook handler must be callable")
        self._order += 1
        registration_id = f"{source or 'runtime'}:{self._order}"
        self._items.append(_Registration(HookEventName(event), handler, source or "runtime", priority, strict, self._order, registration_id))
        self._items.sort(key=lambda item: (-item.priority, item.order))
        return registration_id

    def unregister(self, registration_id: str) -> bool:
        before = len(self._items)
        self._items = [item for item in self._items if item.registration_id != registration_id]
        return len(self._items) != before

    def unregister_source(self, source: str) -> int:
        before = len(self._items)
        self._items = [item for item in self._items if item.source != source]
        return before - len(self._items)

    def handlers(self, event: HookEventName | str) -> int:
        name = HookEventName(event)
        return sum(item.event is name for item in self._items)

    async def dispatch(self, context: HookContext) -> HookDispatch:
        result = HookDispatch()
        seen_patch: dict[str, str] = {}
        for item in self._items:
            if item.event is not context.event:
                continue
            try:
                value = await resolve(item.handler(context))
                hook_result = self._normalize(value)
                for key, patch_value in hook_result.patch.items():
                    previous = seen_patch.get(key)
                    if previous is not None:
                        result.conflicts.append(
                            {"field": key, "first": previous, "second": item.source, "event": context.event.value}
                        )
                    result.patch[key] = patch_value
                    seen_patch[key] = item.source
                result.applied_sources.append(item.source)
                if hook_result.decision is HookDecision.BLOCK:
                    result.blocked = True
                    result.reason = hook_result.reason or f"blocked by hook {item.source}"
                    break
            except Exception as exc:
                diagnostic = HookDiagnostic(item.source, context.event, str(exc), item.strict, {"registration_id": item.registration_id})
                result.diagnostics.append(diagnostic)
                if item.strict:
                    result.blocked = True
                    result.reason = f"strict hook failed: {item.source}"
                    break
        return result

    @staticmethod
    def _normalize(value: Any) -> HookResult:
        if value is None:
            return HookResult()
        if isinstance(value, HookResult):
            return value
        if isinstance(value, Mapping):
            decision = HookDecision(value.get("decision", HookDecision.CONTINUE))
            return HookResult(decision, dict(value.get("patch") or {}), str(value.get("reason") or ""))
        raise TypeError(f"unsupported hook result {type(value).__name__}")

