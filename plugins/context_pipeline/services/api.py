"""按需公开契约成员，保留实例和注册表的所有权。"""

from drifox_zero.application import exports


def _budget():
    from ..core.context import budget

    return exports(budget, "resolve_context_budget")


def _context():
    from ..core import context

    return exports(context, "TextTransformMemo")


def _context_activity():
    from ..core.context import activity

    return exports(activity, "TRIGGER_DETAILS", "activity_label", "clean_activity")


def _context_policy():
    from ..contracts import context_policy

    return exports(
        context_policy,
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


def _context_policy_registry():
    from ..registries import context_policy_registry

    return exports(context_policy_registry, "ContextPolicyRegistry", "ordered_tiers")


def _context_editor():
    from . import context_editor

    return exports(context_editor, *context_editor.__all__)


def _context_settings():
    from ..core.context import config

    return exports(config, "cfg_int", "cfg_ratio", "offload_skip_tools", "prune_skip_tools")


def _pipeline():
    from ..core.context import pipeline

    return exports(pipeline, "ContextPipeline")


def _session_reference():
    from ..core.context import session_reference

    return exports(session_reference, "build_referenced_context")


def _tool_prune():
    from ..core.context import tool_prune

    return exports(tool_prune, "prune_tool_result", "resolve_tool_result_max_len")


def _usage():
    from ..core.context import usage

    return exports(usage, "snapshot_usage_for_hooks")


def _context_policy_api():
    from ..contracts import context_policy

    return exports(context_policy, "SummaryCandidates", "SummaryRequest", "checkpoint_matches", "prefix_digest")


def _activity_api():
    from ..core.context import activity

    return exports(
        activity,
        "SUMMARY_FAILURE_LABELS",
        "activity_label",
        "checkpoint_activity",
        "clean_activity",
        "handoff_content_from_message",
    )


def _budget_api():
    from ..core.context import budget

    return exports(
        budget, "ContextBudgetError", "check_request_budget", "empty_compaction_state", "resolve_context_budget"
    )


def _builder_api():
    from ..core.context import builder

    return exports(builder, "ContextBudgetAllocator")


def _session_reference_api():
    from ..core.context import session_reference

    return exports(session_reference, "ReferencedContext", "reference_ids", "condense_history_session")


def _tool_prune_api():
    from ..core.context import tool_prune

    return exports(tool_prune, "prune_tool_result")


def _usage_api():
    from ..core.context import usage

    return exports(
        usage,
        "session_usage",
        "snapshot_usage_for_hooks",
        internal_store_snapshot="_store_snapshot",
        internal_unified_snap_store="_unified_snap_store",
        internal_unified_snapshot_key="_unified_snapshot_key",
    )


def _context_policy_registry_api():
    from ..registries import context_policy_registry

    return exports(context_policy_registry, "ContextPolicyRegistry")


def register(services):
    services.interface("budget", _budget)
    services.interface("context", _context)
    services.interface("context_activity", _context_activity)
    services.interface("context_policy", _context_policy)
    services.interface("context_policy_registry", _context_policy_registry)
    services.interface("context_editor", _context_editor)
    services.interface("context_settings", _context_settings)
    services.interface("pipeline", _pipeline)
    services.interface("session_reference", _session_reference)
    services.interface("tool_prune", _tool_prune)
    services.interface("usage", _usage)
    services.interface("context_policy_api", _context_policy_api)
    services.interface("activity_api", _activity_api)
    services.interface("budget_api", _budget_api)
    services.interface("builder_api", _builder_api)
    services.interface("session_reference_api", _session_reference_api)
    services.interface("tool_prune_api", _tool_prune_api)
    services.interface("usage_api", _usage_api)
    services.interface("context_policy_registry_api", _context_policy_registry_api)
