"""上下文管理。入口只装配已声明的契约，不创建后台任务。"""


def register_system(services):
    from drifox_zero.capabilities.contributions import publish_contracts

    publish_contracts(services, "context.implementation.register")
    from drifox_zero.loaders.registration import publish

    publish(services)
    from ..bindings import operation

    if services.surface == "runtime":
        services.provide("activity_api", operation("context.activity_api"))
        services.provide("budget", operation("context.budget"))
        services.provide("budget_api", operation("context.budget_api"))
        services.provide("builder_api", operation("context.builder_api"))
        services.provide("context", operation("context.context"))
        services.provide("context_activity", operation("context.context_activity"))
        services.provide("context_editor", operation("context.context_editor"))
        services.provide("context_policy", operation("context.context_policy"))
        services.provide("context_policy_api", operation("context.context_policy_api"))
        services.provide("context_policy_registry", operation("context.context_policy_registry"))
        services.provide("context_policy_registry_api", operation("context.context_policy_registry_api"))
        services.provide("context_settings", operation("context.context_settings"))
        services.provide("pipeline", operation("context.pipeline"))
        services.provide("session_reference", operation("context.session_reference"))
        services.provide("session_reference_api", operation("context.session_reference_api"))
        services.provide("tool_prune", operation("context.tool_prune"))
        services.provide("tool_prune_api", operation("context.tool_prune_api"))
        services.provide("usage", operation("context.usage"))
        services.provide("usage_api", operation("context.usage_api"))
