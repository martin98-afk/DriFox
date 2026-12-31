"""钩子管理。入口只装配已声明的契约，不创建后台任务。"""


def register_system(services):
    from drifox_zero.capabilities.contributions import publish_contracts

    publish_contracts(services, "hook.implementation.register")
    from drifox_zero.loaders.registration import publish

    publish(services)
    from ..bindings import operation

    if services.surface == "runtime":
        services.provide("hook_events", operation("hook.hook_events"))
        services.provide("hook_manager_api", operation("hook.hook_manager_api"))
        services.provide("hook_policy", operation("hook.hook_policy"))
        services.provide("hook_policy_api", operation("hook.hook_policy_api"))
        services.provide("hook_policy_registry", operation("hook.hook_policy_registry"))
        services.provide("conversation_hooks", operation("hook.conversation_hooks"))
        services.provide("tool_hooks", operation("hook.tool_hooks"))
