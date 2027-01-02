"""按需公开契约成员，保留实例和注册表的所有权。"""

from drifox_zero.application import exports


def _context_editor():
    from . import context_editor

    return exports(context_editor, *context_editor.__all__)


def register(services):
    publish_module = services.local_interfaces(register)
    publish_module("budget", "..core.context.budget", "resolve_context_budget")
    publish_module("context", "..core.context", "TextTransformMemo")
    publish_module("context_activity", "..core.context.activity", "TRIGGER_DETAILS", "activity_label", "clean_activity", "token_breakdown")
    publish_module(
        "context_policy",
        "..contracts.context_policy",
        "BudgetResult",
        "CACHE_INVALIDATE",
        "CACHE_NONE",
        "CACHE_PRESERVE",
        "STAGE_INGEST",
        "STAGE_SEND",
        "STAGE_UI",
        "SummaryCandidates",
        "SummaryRequest",
        "TierOutcome",
        "checkpoint_matches",
        "needs_tool_projection",
        "prefix_digest",
        "user_text",
    )
    publish_module(
        "context_policy_registry", "..registries.context_policy_registry", "ContextPolicyRegistry", "ordered_tiers"
    )
    services.interface("context_editor", _context_editor)
    publish_module(
        "context_settings", "..core.context.config", "cfg_int", "cfg_ratio", "offload_skip_tools", "prune_skip_tools"
    )
    publish_module("pipeline", "..core.context.pipeline", "ContextPipeline")
    publish_module("session_reference", "..core.context.session_reference", "build_referenced_context")
    publish_module("tool_prune", "..core.context.tool_prune", "prune_tool_result", "resolve_tool_result_max_len")
    publish_module("usage", "..core.context.usage", "snapshot_usage_for_hooks")
    publish_module(
        "context_policy_api",
        "..contracts.context_policy",
        "SummaryCandidates",
        "SummaryRequest",
        "checkpoint_matches",
        "prefix_digest",
    )
    publish_module(
        "activity_api",
        "..core.context.activity",
        "SUMMARY_FAILURE_LABELS",
        "activity_label",
        "checkpoint_activity",
        "clean_activity",
        "handoff_content_from_message",
    )
    publish_module(
        "budget_api",
        "..core.context.budget",
        "ContextBudgetError",
        "check_request_budget",
        "empty_compaction_state",
        "resolve_context_budget",
    )
    publish_module("builder_api", "..core.context.builder", "ContextBudgetAllocator")
    publish_module(
        "session_reference_api",
        "..core.context.session_reference",
        "ReferencedContext",
        "reference_ids",
        "condense_history_session",
    )
    publish_module("tool_prune_api", "..core.context.tool_prune", "prune_tool_result")
    publish_module(
        "usage_api",
        "..core.context.usage",
        "session_usage",
        "snapshot_usage_for_hooks",
        internal_store_snapshot="_store_snapshot",
        internal_unified_snap_store="_unified_snap_store",
        internal_unified_snapshot_key="_unified_snapshot_key",
    )
    publish_module("context_policy_registry_api", "..registries.context_policy_registry", "ContextPolicyRegistry")
