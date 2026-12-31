"""按需公开契约成员，保留实例和注册表的所有权。"""


def _create_executor(*args, **kwargs):
    from ..registries.subagent_executor_registry import create_executor

    return create_executor(*args, **kwargs)


def _executor_kinds():
    from ..registries.subagent_executor_registry import SubAgentExecutorRegistry

    return SubAgentExecutorRegistry.get_instance().kinds()


def _run_scoped(*args, **kwargs):
    from ..execution.scoped import run_scoped

    return run_scoped(*args, **kwargs)


def _metrics_archive(*args, **kwargs):
    from .metrics_archive import metrics_archive

    return metrics_archive(*args, **kwargs)


def register(services):
    publish_module = services.local_interfaces(register)
    services.provide("metrics_archive", _metrics_archive)
    services.provide("run_scoped", _run_scoped)
    services.provide("create_executor", _create_executor)
    services.provide("executor_kinds", _executor_kinds)
    publish_module("loop_policy", "..contracts.loop_policy", "LoopDecision", "LoopState")
    publish_module("loop_policy_registry", "..registries.loop_policy_registry", "LoopPolicyRegistry")
    publish_module(
        "subagent",
        "..contracts.subagent",
        "MODEL_TIERS",
        "model_profile_parameter",
        "model_tier_parameter",
        "normalize_model_profiles",
    )
    publish_module("subagent_executor_registry", "..registries.subagent_executor_registry", "SubAgentExecutorRegistry")
    publish_module(
        "delegation", "..execution.delegation", "ExternalSubAgentExecutor", "SubAgentExecutor", "visible_reply"
    )
    publish_module(
        "runtime_audit_api", "..execution.runtime_audit", "active_turn", "project", "result", "scope", "targets"
    )
    publish_module("connection", "..connection", "RuntimeConnection")
    publish_module("team_review_api", "..execution.team_review", "review_member_tool")
