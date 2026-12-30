"""Fox Runtime public API.

The package is intentionally independent from PyQt, DriFox UI modules and any
specific model SDK. Hosts provide the model, tools, permissions, context policy
and transcript store through the protocols in :mod:`fox_runtime.ports`.
"""

from .engine import AgentEngine, AgentSession
from .coding import create_coding_tools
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
    ApprovalPort,
    ModelPort,
    PermissionDecision,
    PermissionPort,
    ToolPort,
    ToolRegistry,
    ToolSpec,
    TranscriptStore,
)
from .transcript import InMemoryTranscriptStore, JsonlTranscriptStore
from .capabilities import CapabilityLease, LeasePermission
from .evidence import EvidenceEdge, EvidenceGraph, EvidenceNode
from .host import DriFoxHost, FoxRuntimeHost, HostConfig
from .context import ContextPipeline, ContextStage
from .approval import ApprovalBroker, ApprovalRequest
from .hooks import HookContext, HookDecision, HookDispatch, HookEventName, HookRegistry, HookResult
from .plugins import PluginManifest, RuntimePluginHost

__all__ = [
    "create_coding_tools",
    "AgentEngine",
    "AgentSession",
    "AgentCoordinator",
    "AgentDefinition",
    "AuditLevel",
    "AssistantResponse",
    "ContextPort",
    "ApprovalPort",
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
    "CapabilityLease",
    "LeasePermission",
    "EvidenceEdge",
    "EvidenceGraph",
    "EvidenceNode",
    "DriFoxHost",
    "FoxRuntimeHost",
    "HostConfig",
    "ContextPipeline",
    "ContextStage",
    "ApprovalBroker",
    "ApprovalRequest",
    "HookContext",
    "HookDecision",
    "HookDispatch",
    "HookEventName",
    "HookRegistry",
    "HookResult",
    "PluginManifest",
    "RuntimePluginHost",
]

