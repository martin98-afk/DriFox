"""智能体运行时管理。入口只装配已声明的契约，不创建后台任务。"""


def register_system(services):
    from drifox_zero.capabilities.contributions import publish_contracts

    publish_contracts(services, "runtime.implementation.register")
    from drifox_zero.loaders.registration import publish

    publish(services)
    from ..bindings import operation

    if services.surface == "ui":
        from .observations import register

        register(services)
    if services.surface == "runtime":
        services.provide("run_scoped", operation("runtime.run_scoped"))
        from .api import register

        register(services)
        services.provide("connection", operation("runtime.connection"))
        services.provide("loop_policy", operation("runtime.loop_policy"))
        services.provide("loop_policy_registry", operation("runtime.loop_policy_registry"))
        services.provide("create_executor", operation("runtime.create_executor"))
        services.provide("executor_kinds", operation("runtime.executor_kinds"))
        services.provide("runtime_audit_api", operation("runtime.runtime_audit_api"))
        services.provide("subagent", operation("runtime.subagent"))
        services.provide("subagent_executor_registry", operation("runtime.subagent_executor_registry"))
        services.provide("delegation", operation("runtime.delegation"))
        services.provide("team_review_api", operation("runtime.team_review_api"))
