"""权限与审批管理。入口只装配已声明的契约，不创建后台任务。"""


def register_system(services):
    from drifox_zero.capabilities.contributions import publish_contracts

    publish_contracts(services, "permission.implementation.register")
    from ..bindings import factory, operation, route

    if services.surface == "runtime":
        services.provide("rules", operation("permission.rules"))
        services.provide("approval_api", operation("permission.approval_api"))
        services.provide("approval_review", operation("permission.approval_review"))
        services.provide("broker_api", operation("permission.broker_api"))
        services.provide("session_interaction_api", operation("permission.session_interaction_api"))
    elif services.surface == "ui":
        services.register("session.interaction", route("session.interaction", "permission.ui_session_interaction"))
