"""统一模型管理。入口只装配已声明的契约，不创建后台任务。"""


def register_system(services):
    from drifox_zero.capabilities.contributions import publish_contracts

    publish_contracts(services, "model.implementation.register")
    from drifox_zero.loaders.registration import publish

    publish(services)
    from ..bindings import operation

    if services.surface == "runtime":
        services.provide("cache_usage", operation("model.cache_usage"))
        services.provide("completion", operation("model.completion"))
        services.provide("error_handler_api", operation("model.error_handler_api"))
        services.provide("inference", operation("model.inference"))
        services.provide("message_serializer", operation("model.message_serializer"))
        services.provide("model_adapter", operation("model.model_adapter"))
        services.provide("model_adapter_registry", operation("model.model_adapter_registry"))
        services.provide("model_capabilities_api", operation("model.model_capabilities_api"))
        services.provide("model_catalog", operation("model.model_catalog"))
        services.provide("model_declarations", operation("model.model_declarations"))
        services.provide("model_discovery", operation("model.model_discovery"))
        services.provide("model_exchange_api", operation("model.model_exchange_api"))
        services.provide("model_meta", operation("model.model_meta"))
        services.provide("model_metadata", operation("model.model_metadata"))
        services.provide("model_refresh", operation("model.model_refresh"))
        services.provide("model_selection", operation("model.model_selection"))
        services.provide("protocol_dispatch", operation("model.protocol_dispatch"))
        services.provide("protocol_dispatch_api", operation("model.protocol_dispatch_api"))
        services.provide("provider_catalog", operation("model.provider_catalog"))
        services.provide("provider_loader", operation("model.provider_loader"))
        services.provide("provider_models", operation("model.provider_models"))
        services.provide("provider_profile_api", operation("model.provider_profile_api"))
        services.provide("provider_profiles", operation("model.provider_profiles"))
        services.provide("provider_registry", operation("model.provider_registry"))
        services.provide("provider_save_plan", operation("model.provider_save_plan"))
        services.provide("request_control", operation("model.request_control"))
        services.provide("request_control_api", operation("model.request_control_api"))
        services.provide("tool_requests", operation("model.tool_requests"))
        services.provide("requests", operation("model.requests"))
        services.provide("retry_helper_api", operation("model.retry_helper_api"))
        services.provide("selection_api", operation("model.selection_api"))
        services.provide("selector_data", operation("model.selector_data"))
        services.provide("serializer_registry", operation("model.serializer_registry"))
        services.provide("stream_sink", operation("model.stream_sink"))
        services.provide("stream_sink_registry", operation("model.stream_sink_registry"))
        services.provide("stream_validation", operation("model.stream_validation"))
        services.provide("transport_choices", operation("model.transport_choices"))
        services.provide("transport_registry", operation("model.transport_registry"))
    elif services.surface == "ui":
        from ..capabilities.ui_core import register

        register(services)
    elif services.surface == "tool":
        from ..capabilities.tool_core import register

        register(services)
