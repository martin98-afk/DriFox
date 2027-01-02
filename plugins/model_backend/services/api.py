"""按需公开契约成员，保留实例和注册表的所有权。"""

from drifox_zero.application import exports


def _provider_catalog():
    from . import provider_catalog

    return exports(
        provider_catalog,
        "get",
        "display_template",
        "display_templates",
        "names",
        "capability_types",
        "has_balance_support",
        "ensure_loaded",
        "is_ready",
        "add_ready_listener",
        all="all_providers",
    )


def _model_refresh(*args, stop_if_started=False, **kwargs):
    from ..core.modelmeta.model_refresh_service import ModelRefreshService

    if stop_if_started:
        if ModelRefreshService._instance is not None:
            ModelRefreshService._instance.stop()
        return None
    return ModelRefreshService.get_instance(*args, **kwargs)


def _transport_choices():
    from ..registries.transport_registry import TransportRegistry

    return tuple(
        (tid, getattr(transport, "display_name", None) or tid)
        for tid, transport in TransportRegistry.get_instance().transports().items()
    )


def register(services):
    publish_module = services.local_interfaces(register)
    services.interface("provider_catalog", _provider_catalog)
    publish_module(
        "model_selection",
        "..core.modelmeta.selection",
        "provider_configs",
        "provider_models",
        "resolve_config",
        "normalize_thinking",
        "model_values",
        "declared_values",
        "parameter_snapshot",
        "provider_id",
        "match_model",
        "matching_providers",
        "disambiguate",
        "model_belongs",
        "history_target",
        "message_target_v1",
        "session_target",
        "describe_effort",
        "effective_session_config",
        "set_effort",
        "cycle_effort",
        "query_target",
        "provider_target",
        "finalize_config",
        "reload_window_selection",
        "provider_edit_target",
        "assistant_model_choices_v1",
        "frontend_model_options",
        "frontend_selector_projection",
        "approval_model_tree",
        "frontend_new_session_selection",
        "frontend_has_chat_provider",
        "frontend_send_model_status",
    )
    publish_module(
        "provider_models",
        "..core.modelmeta.provider_models",
        "is_text_chat_model",
        "filter_fetched_models",
        "fetch_provider_models",
    )
    services.provide("model_refresh", _model_refresh)
    publish_module("cache_usage", "..contracts.cache_usage", "cache_read_tokens", "field_value")
    publish_module("completion", "..inference.request", "isolated_completion")
    services.provide("transport_choices", _transport_choices)
    publish_module("message_serializer", "..contracts.message_serializer", "SerializeContext", "SerializeResult")
    publish_module("model_adapter", "..contracts.model_adapter", "ProtocolFlags")
    publish_module("model_adapter_registry", "..registries.model_adapter_registry", "ModelAdapterRegistry")
    publish_module(
        "model_catalog",
        "..core.modelmeta.models_dev_sync",
        "get_dynamic_models",
        "join_pending_refresh",
        "refresh_dynamic_models_async",
        "refresh_in_progress",
    )
    publish_module(
        "model_declarations",
        "..core.modelmeta.model_declarations",
        "apply_declarations",
        "apply_protocol_entry",
        "describe_source",
        "read_declarations",
        "read_protocol_entry",
    )
    publish_module(
        "editor_settings",
        "..core.modelmeta.editor_settings",
        "select_default_v1",
        "remove_provider_v1",
        "provider_choices_v1",
        "provider_status_v1",
        "on_providers_ready_v1",
        "warm_provider_choices_v1",
        "provider_template",
        "quota_templates",
        "provider_icon",
        "provider_info",
        "provider_login",
        "restore_login",
        "remember_selection",
        "save_parameters",
        "save_provider",
        "declaration_snapshot",
        "protocol_options",
        "save_declarations",
        "source_label",
        "initial_models",
        "switched_models",
        "merge_fetched_models",
        "failed_fetch_status",
        "catalog_status",
        "refresh_catalog",
        "start_provider_refresh",
        "stop_provider_refresh",
        "subscribe_provider_refresh",
        "provider_group",
        "provider_group_key",
        "saved_provider_rows",
        "provider_wall_projection",
        "reorder_saved_providers",
        "provider_model_rows",
        "provider_model_counts",
        "prepare_provider_edit",
        "editor_recent_models",
        "sync_local_provider",
        "model_discovery_missing_field",
        "normalize_model_discovery",
        "fetch_model_preview",
        "fetch_provider_models",
        "filter_fetched_models",
    )
    publish_module(
        "model_discovery",
        "..core.modelmeta.model_refresh_service",
        "ModelRefreshService",
        "STATUS_OK",
        "STATUS_UNREACHABLE",
        "now_ts_str",
    )
    publish_module("model_meta", "..capabilities.model_meta", "model_enumerate", "provider_list", "directory")
    publish_module(
        "model_metadata",
        "..core.modelmeta.model_capabilities",
        "DECLARED_CAPABILITY_KEYS",
        "apply_model_defaults",
        "get_model_capabilities",
        "model_display_batch",
        "normalize_reasoning_effort",
        "resolve_capabilities_for_model",
        "resolve_context_limit",
        "resolve_max_output_tokens",
        "resolve_model_capabilities",
    )
    publish_module(
        "protocol_dispatch", "..inference.protocol_dispatch", "RESPONSES_TRANSPORT_ID", "resolve_transport_target"
    )
    publish_module(
        "provider_loader", "..loaders.provider_loader", "registered_plugins", "align_enabled", "change_plugin"
    )
    publish_module(
        "provider_profiles",
        "..core.modelmeta.provider_profile",
        "ProviderConfigCollision",
        "apply_provider_save",
        "chat_fallback_candidate",
        "compute_provider_config_id",
        "clean_provider_lists",
        "recent_models",
        "detect_provider_family",
        "get_provider_profile",
        "resolve_capability_type",
        "resolve_extra_headers",
    )
    publish_module(
        "provider_registry",
        "..registries.provider_registry",
        "ProviderDef",
        "ProviderRegistry",
        "QuotaField",
        "make_bearer_balance_fetcher",
    )
    publish_module(
        "provider_save_plan",
        "..core.modelmeta.provider_save_plan",
        "build_provider_save_plan",
        "collect_extra_fields",
        "filter_disabled_models",
        "is_model_disabled",
    )
    publish_module(
        "request_control",
        "..contracts.request_control",
        "ResponseTimeout",
        "TransportHTTPError",
        "UploadTimeout",
        "current_request",
    )
    publish_module("selector_data", "..core.modelmeta.selector_data", "build_selector_provider_data")
    publish_module("serializer_registry", "..registries.serializer_registry", "SerializerRegistry")
    publish_module("stream_sink", "..contracts.stream_sink", "SinkContext", "StreamEvent", "StreamInterruptedError")
    publish_module("stream_sink_registry", "..registries.stream_sink_registry", "StreamSinkRegistry")
    publish_module("stream_validation", "..contracts.stream_validation", "require_stream_finish")
    publish_module("transport_registry", "..registries.transport_registry", "TransportRegistry")
    publish_module(
        "selection_api", "..core.modelmeta.selection", "ContextWindow", "ModelSelection",
        "describe_effort", "effective_session_config", "set_effort", "cycle_effort",
    )
    publish_module(
        "request_control_api",
        "..contracts.request_control",
        "MAX_SENDS",
        "RequestControl",
        "network_cause",
        "proxy_fingerprint",
    )
    publish_module(
        "requests",
        "..inference.request",
        "RequestContext",
        "collect_summary",
        "completion_for",
        "prepare_draft",
        "completion_target",
        "isolated_completion",
        "request_history",
    )
    publish_module(
        "tool_requests",
        "..inference.tool_request",
        "ToolRequest",
        "serialize",
        "protocol_flags",
        "stream",
        "ToolStream",
    )
    publish_module(
        "provider_profile_api",
        "..core.modelmeta.provider_profile",
        "get_provider_profile",
        "resolve_extra_headers",
        "resolve_token_ratio",
    )
    publish_module("retry_helper_api", "..inference.error_handler.retry_helper", "create_api_call_with_retry")
    publish_module(
        "model_capabilities_api",
        "..core.modelmeta.model_capabilities",
        "ABSOLUTE_FALLBACK_CEILING",
        "get_caps_max_output_tokens",
        "resolve_context_limit",
        "resolve_max_output_tokens",
        "resolve_model_capabilities",
    )
    publish_module("inference", "..inference.session", "SessionModel", "model_info")
    publish_module("model_exchange_api", "..inference.model_exchange", "ModelExchange")
    publish_module("error_handler_api", "..inference.error_handler", "create_api_call_with_retry")
    publish_module("protocol_dispatch_api", "..inference.protocol_dispatch", "resolve_transport_target")
