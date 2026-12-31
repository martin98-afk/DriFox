"""Per-call tool context for shared executors."""

from __future__ import annotations

from contextvars import ContextVar, Token
from typing import Any

_active_tool_context: ContextVar[dict[str, Any] | None] = ContextVar("drifox_active_tool_context", default=None)


def get_active_tool_context() -> dict[str, Any]:
    """Return the context for the tool call running in this execution context."""
    return _active_tool_context.get() or {}


def activate_tool_context(context: dict[str, Any]) -> Token[dict[str, Any] | None]:
    """Activate a per-call context and return the token needed to restore it."""
    return _active_tool_context.set(dict(context))


def reset_tool_context(token: Token[dict[str, Any] | None]) -> None:
    """Restore the previous per-call context."""
    _active_tool_context.reset(token)
