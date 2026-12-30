"""按需公开契约成员，保留实例和注册表的所有权。"""

from drifox_zero.application import exports


def _register_executor(kind, factory, plugin_name):
    from ..registries.subagent_executor_registry import SubAgentExecutorRegistry

    return SubAgentExecutorRegistry.get_instance().register(kind, factory, plugin_name)


def _remove_executors(plugin_name):
    from ..registries.subagent_executor_registry import SubAgentExecutorRegistry

    return SubAgentExecutorRegistry.get_instance().unregister_plugin(plugin_name)


def _loop_policy():
    from ..contracts import loop_policy

    return exports(loop_policy, "LoopDecision", "LoopState")


def _loop_policy_registry():
    from ..registries import loop_policy_registry

    return exports(loop_policy_registry, "LoopPolicyRegistry")


def _subagent():
    from ..contracts import subagent

    return exports(
        subagent, "MODEL_TIERS", "model_profile_parameter", "model_tier_parameter", "normalize_model_profiles"
    )


def _subagent_executor_registry():
    from ..registries import subagent_executor_registry

    return exports(subagent_executor_registry, "SubAgentExecutorRegistry", "create_executor")


def _delegation():
    from ..execution import delegation

    return exports(delegation, "ExternalSubAgentExecutor", "SubAgentExecutor", "visible_reply")


def _runtime_audit_api():
    from ..execution import runtime_audit

    return exports(runtime_audit, "active_turn", "project", "result", "scope", "targets")


def _run_scoped(*args, **kwargs):
    from ..execution.scoped import run_scoped

    return run_scoped(*args, **kwargs)


def _connection():
    from .. import connection

    return exports(connection, "RuntimeConnection")


def _team_review_api():
    from ..execution import team_review

    return exports(team_review, "review_member_tool")


def register(services):
    services.provide("run_scoped", _run_scoped)
    services.provide("register_executor", _register_executor)
    services.provide("remove_executors", _remove_executors)
    services.interface("loop_policy", _loop_policy)
    services.interface("loop_policy_registry", _loop_policy_registry)
    services.interface("subagent", _subagent)
    services.interface("subagent_executor_registry", _subagent_executor_registry)
    services.interface("delegation", _delegation)
    services.interface("runtime_audit_api", _runtime_audit_api)
    services.interface("connection", _connection)
    services.interface("team_review_api", _team_review_api)
