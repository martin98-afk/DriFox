"""按需公开契约成员，保留实例和注册表的所有权。"""

from drifox_zero.application import exports


def _provider_catalog():
    from . import provider_catalog

    return exports(
        provider_catalog,
        "get",
        "names",
        "capability_types",
        "has_balance_support",
        "ensure_loaded",
        "is_ready",
        "add_ready_listener",
        all="all_providers",
    )


def _model_selection():
    from ..core.modelmeta import selection

    return exports(
        selection,
        "provider_configs",
        "provider_models",
        "resolve_config",
        "provider_id",
        "match_model",
        "model_belongs",
        "history_target",
        "query_target",
        "provider_target",
        "finalize_config",
    )


def _provider_models():
    from ..core.modelmeta import provider_models

    return exports(provider_models, "is_text_chat_model", "filter_fetched_models", "fetch_provider_models")


def _model_refresh(*args, **kwargs):
    from ..core.modelmeta.model_refresh_service import ModelRefreshService

    return ModelRefreshService.get_instance(*args, **kwargs)


def _cache_usage():
    from ..contracts import cache_usage

    return exports(cache_usage, "cache_read_tokens", "field_value")


def _completion():
    from ..inference import request

    return exports(request, "isolated_completion")


def _transport_choices():
    from ..registries.transport_registry import TransportRegistry

    return tuple(
        (tid, getattr(transport, "display_name", None) or tid)
        for tid, transport in TransportRegistry.get_instance().transports().items()
    )


def _message_serializer():
    from ..contracts import message_serializer

    return exports(message_serializer, "SerializeContext", "SerializeResult")


def _model_adapter():
    from ..contracts import model_adapter

    return exports(model_adapter, "ProtocolFlags")


def _model_adapter_registry():
    from ..registries import model_adapter_registry

    return exports(model_adapter_registry, "ModelAdapterRegistry")


def _model_catalog():
    from ..core.modelmeta import models_dev_sync

    return exports(
        models_dev_sync,
        "get_dynamic_models",
        "join_pending_refresh",
        "refresh_dynamic_models_async",
        "refresh_in_progress",
    )


def _model_declarations():
    from ..core.modelmeta import model_declarations

    return exports(
        model_declarations,
        "apply_declarations",
        "apply_protocol_entry",
        "describe_source",
        "read_declarations",
        "read_protocol_entry",
    )


def _model_discovery():
    from ..core.modelmeta import model_refresh_service

    return exports(model_refresh_service, "ModelRefreshService", "STATUS_OK", "STATUS_UNREACHABLE", "now_ts_str")


def _model_meta():
    from ..capabilities import model_meta

    return exports(model_meta, "model_enumerate", "provider_list")


def _model_metadata():
    from ..core.modelmeta import model_capabilities

    return exports(
        model_capabilities,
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


def _protocol_dispatch():
    from ..inference import protocol_dispatch

    return exports(protocol_dispatch, "RESPONSES_TRANSPORT_ID", "resolve_transport_target")


def _provider_loader():
    from ..loaders import provider_loader

    return exports(provider_loader, "registered_plugins", "align_enabled", "change_plugin")


def _provider_profiles():
    from ..core.modelmeta import provider_profile

    return exports(
        provider_profile,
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


def _provider_registry():
    from ..registries import provider_registry

    return exports(provider_registry, "ProviderDef", "ProviderRegistry", "QuotaField", "make_bearer_balance_fetcher")


def _provider_save_plan():
    from ..core.modelmeta import provider_save_plan

    return exports(
        provider_save_plan,
        "build_provider_save_plan",
        "collect_extra_fields",
        "filter_disabled_models",
        "is_model_disabled",
    )


def _request_control():
    from ..contracts import request_control

    return exports(request_control, "ResponseTimeout", "TransportHTTPError", "UploadTimeout", "current_request")


def _selector_data():
    from ..core.modelmeta import selector_data

    return exports(selector_data, "build_selector_provider_data")


def _serializer_registry():
    from ..registries import serializer_registry

    return exports(serializer_registry, "SerializerRegistry")


def _stream_sink():
    from ..contracts import stream_sink

    return exports(stream_sink, "SinkContext", "StreamEvent", "StreamInterruptedError")


def _stream_sink_registry():
    from ..registries import stream_sink_registry

    return exports(stream_sink_registry, "StreamSinkRegistry")


def _stream_validation():
    from ..contracts import stream_validation

    return exports(stream_validation, "require_stream_finish")


def _transport_registry():
    from ..registries import transport_registry

    return exports(transport_registry, "TransportRegistry")


def _selection_api():
    from ..core.modelmeta import selection

    return exports(selection, "ContextWindow", "ModelSelection")


def _request_control_api():
    from ..contracts import request_control

    return exports(request_control, "MAX_SENDS", "RequestControl", "network_cause", "proxy_fingerprint")


def _tool_requests():
    from ..inference import tool_request

    return exports(tool_request, "ToolRequest", "serialize", "protocol_flags", "stream", "ToolStream")


def _requests():
    from ..inference import request

    return exports(
        request, "RequestContext", "collect_summary", "completion_for", "completion_target", "isolated_completion", "request_history"
    )


def _provider_profile_api():
    from ..core.modelmeta import provider_profile

    return exports(provider_profile, "get_provider_profile", "resolve_extra_headers", "resolve_token_ratio")


def _retry_helper_api():
    from ..inference.error_handler import retry_helper

    return exports(retry_helper, "create_api_call_with_retry")


def _model_capabilities_api():
    from ..core.modelmeta import model_capabilities

    return exports(
        model_capabilities,
        "ABSOLUTE_FALLBACK_CEILING",
        "get_caps_max_output_tokens",
        "resolve_context_limit",
        "resolve_max_output_tokens",
        "resolve_model_capabilities",
    )


def _inference():
    from ..inference import session

    return exports(session, "SessionModel", "model_info")


def _model_exchange_api():
    from ..inference import model_exchange

    return exports(model_exchange, "ModelExchange")


def _error_handler_api():
    from ..inference import error_handler

    return exports(error_handler, "create_api_call_with_retry")


def _protocol_dispatch_api():
    from ..inference import protocol_dispatch

    return exports(protocol_dispatch, "resolve_transport_target")


def register(services):
    services.interface("provider_catalog", _provider_catalog)
    services.interface("model_selection", _model_selection)
    services.interface("provider_models", _provider_models)
    services.provide("model_refresh", _model_refresh)
    services.interface("cache_usage", _cache_usage)
    services.interface("completion", _completion)
    services.provide("transport_choices", _transport_choices)
    services.interface("message_serializer", _message_serializer)
    services.interface("model_adapter", _model_adapter)
    services.interface("model_adapter_registry", _model_adapter_registry)
    services.interface("model_catalog", _model_catalog)
    services.interface("model_declarations", _model_declarations)
    services.interface("model_discovery", _model_discovery)
    services.interface("model_meta", _model_meta)
    services.interface("model_metadata", _model_metadata)
    services.interface("protocol_dispatch", _protocol_dispatch)
    services.interface("provider_loader", _provider_loader)
    services.interface("provider_profiles", _provider_profiles)
    services.interface("provider_registry", _provider_registry)
    services.interface("provider_save_plan", _provider_save_plan)
    services.interface("request_control", _request_control)
    services.interface("selector_data", _selector_data)
    services.interface("serializer_registry", _serializer_registry)
    services.interface("stream_sink", _stream_sink)
    services.interface("stream_sink_registry", _stream_sink_registry)
    services.interface("stream_validation", _stream_validation)
    services.interface("transport_registry", _transport_registry)
    services.interface("selection_api", _selection_api)
    services.interface("request_control_api", _request_control_api)
    services.interface("requests", _requests)
    services.interface("tool_requests", _tool_requests)
    services.interface("provider_profile_api", _provider_profile_api)
    services.interface("retry_helper_api", _retry_helper_api)
    services.interface("model_capabilities_api", _model_capabilities_api)
    services.interface("inference", _inference)
    services.interface("model_exchange_api", _model_exchange_api)
    services.interface("error_handler_api", _error_handler_api)
    services.interface("protocol_dispatch_api", _protocol_dispatch_api)
