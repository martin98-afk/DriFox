"""Fox Runtime public API.

The package is intentionally independent from PyQt, DriFox UI modules and any
specific model SDK. Hosts provide the model, tools, permissions, context policy
and transcript store through the protocols in :mod:`fox_runtime.ports`.
"""

from .engine import AgentEngine, AgentSession
from .coordinator import AgentCoordinator, AgentDefinition, DelegationRequest, DelegationResult
from .context_audit import AuditLevel, ContextProjection, HeuristicTokenizer, TokenLedger, TokenRoute, TokenSpan, TokenizerPort
from .events import EngineEvent, EventType
from .models import (
    AssistantResponse,
    Message,
    ModelRequest,
    RunResult,
    RunStatus,
    ToolCall,
    ToolResult,
)
from .ports import (
    ContextPort,
    ModelPort,
    PermissionDecision,
    PermissionPort,
    ToolPort,
    ToolRegistry,
    ToolSpec,
    TranscriptStore,
)
from .transcript import InMemoryTranscriptStore, JsonlTranscriptStore

__all__ = [
    "AgentEngine",
    "AgentSession",
    "AgentCoordinator",
    "AgentDefinition",
    "AuditLevel",
    "AssistantResponse",
    "ContextPort",
    "ContextProjection",
    "EngineEvent",
    "EventType",
    "HeuristicTokenizer",
    "InMemoryTranscriptStore",
    "JsonlTranscriptStore",
    "DelegationRequest",
    "DelegationResult",
    "Message",
    "ModelPort",
    "ModelRequest",
    "PermissionDecision",
    "PermissionPort",
    "RunResult",
    "RunStatus",
    "ToolCall",
    "ToolPort",
    "ToolRegistry",
    "ToolResult",
    "ToolSpec",
    "TokenLedger",
    "TokenRoute",
    "TokenSpan",
    "TokenizerPort",
    "TranscriptStore",
]

