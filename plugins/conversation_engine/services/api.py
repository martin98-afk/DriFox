"""本插件发布的进程内接口。实现按需加载，跨插件只能取得逐项列出的成员。"""

from drifox_zero.application import exports


def _agents(*args, **kwargs):
    from ..core.conversation.agent import AgentManager

    return AgentManager.get_instance(*args, **kwargs)


def _commands(*args, **kwargs):
    from ..core.commands.command_manager import CommandManager

    return CommandManager.get_instance(*args, **kwargs)


def _memory(*args, **kwargs):
    from ..core.conversation.memory_manager import MemoryManagerCore

    return MemoryManagerCore.get_instance(*args, **kwargs)


def _model_refresh(*args, **kwargs):
    from ..core.modelmeta.model_refresh_service import ModelRefreshService

    return ModelRefreshService.get_instance(*args, **kwargs)


def _action_queue():
    from ..core.conversation import action_queue

    return exports(
        action_queue,
        "add_enqueue_observer",
        "get_action_queue",
        "register_immediate_handler",
        "remove_enqueue_observer",
        "submit_immediate",
        "unregister_immediate_handler",
    )


def _activity_feed():
    from ..core.conversation import activity_feed

    return exports(activity_feed, "publish", "EV_CONVERSATION_ACTIVITY", "activity_bus", "snapshot")


def _agent_policy():
    from ..core.conversation import agent

    return exports(agent, "Agent", "PermissionResolver", "create_agent_manager", "resolve_denied_tools")


def _approval_review():
    from ..core.conversation import approval

    return exports(
        approval, "APPROVAL_REVIEW_TIMEOUT_SEC", "ApprovalReviewTask",
        "classify_permission_source", "grade_permission_risk", "build_permission_impact",
    )


def _budget():
    from ..core.context import budget

    return exports(budget, "resolve_context_budget")


def _builtin_commands():
    from ..core.commands import builtin_commands

    return exports(
        builtin_commands,
        "FunctionCommandHandlers",
        "commands_registered",
        "register_all_commands",
        "reload_agent_commands",
        "reload_all_commands",
        "reload_plugin_commands",
        "set_agent_command_enabled",
        rebind_command_shortcuts="_rebind_command_shortcuts",
    )


def _builtin_fallback():
    from ..registries import _builtin_fallback

    return exports(_builtin_fallback, "BuiltInNoopStorageEngine")


def _cache_usage():
    from ..contracts import cache_usage

    return exports(cache_usage, "cache_read_tokens", "field_value")


def _chat_engine():
    from ..core.engines import ui

    return exports(ui, "ChatEngine")


def _chat_session():
    from ..core.conversation import chat_session

    return exports(chat_session, "ChatSession", "SessionManager", "is_default_title")


def _chat_worker():
    from ..core.workers import chat_worker

    return exports(chat_worker, "compress_data_uri")


def _command_parser():
    from ..core.commands import command_manager

    return exports(command_manager, "CommandManager", "CommandNeedDegrade", "CommandParameter", "CommandType")


def _completion():
    from ..core.context import request

    return exports(request, "isolated_completion")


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


def _context_editor():
    from . import context_editor

    return exports(context_editor, *context_editor.__all__)


def _transport_choices():
    from ..registries.transport_registry import TransportRegistry

    return tuple(
        (tid, getattr(transport, "display_name", None) or tid)
        for tid, transport in TransportRegistry.get_instance().transports().items()
    )


def _register_executor(kind, factory, plugin_name):
    from ..registries.subagent_executor_registry import SubAgentExecutorRegistry

    return SubAgentExecutorRegistry.get_instance().register(kind, factory, plugin_name)


def _remove_executors(plugin_name):
    from ..registries.subagent_executor_registry import SubAgentExecutorRegistry

    return SubAgentExecutorRegistry.get_instance().unregister_plugin(plugin_name)


def _context_policy_registry():
    from ..registries import context_policy_registry

    return exports(context_policy_registry, "ContextPolicyRegistry", "ordered_tiers")


def _context_settings():
    from ..core.context import config

    return exports(config, "cfg_int", "cfg_ratio", "offload_skip_tools", "prune_skip_tools")


def _conversation_activity():
    from ..core.conversation import activity

    return exports(activity, "ActivityRow", "ActivityState")


def _dialogue_engine():
    from ..contracts import dialogue_engine

    return exports(dialogue_engine, "ClassEngineFactory", "ENGINE_SLOT_UI", "EngineFactory")


def _agent_runtime():
    from ..contracts import agent_runtime

    return exports(agent_runtime, "AgentRuntime", "AgentStep", "AgentTurn")


def _agent_runtimes():
    from ..registries import agent_runtime_registry

    return exports(
        agent_runtime_registry,
        "AgentRuntimeRegistry",
        "runtime_options",
        "selection",
        "selectable",
        "normalize_id",
        "session_choice",
        "set_session_choice",
        "inherit",
        "team_choice",
    )


def _engine_registry():
    from ..registries import engine_registry

    return exports(engine_registry, "EngineRegistry", "create_engine_for_slot")


def _hook_events():
    from ..core.hooks import hook_manager

    return exports(
        hook_manager,
        "HookDecision",
        "HookManager",
        "HookMatchRule",
        "HOOK_EVENT_ORDER",
        "trigger_plugin_changed_hook",
    )


def _hook_policy():
    from ..contracts import hook_policy

    return exports(
        hook_policy,
        "HookDecision",
        "HookEvent",
        "BuildSystemPromptEvent",
        "PreUserMessageEvent",
        "PostUserMessageEvent",
        "PreAssistantMessageEvent",
        "PostAssistantMessageEvent",
        "PluginChangedEvent",
        "PostToolUseEvent",
        "PreToolUseEvent",
        "SessionStartEvent",
        "StopEvent",
        "TeamMailEvent",
    )


def _hook_policy_registry():
    from ..registries import hook_policy_registry

    return exports(hook_policy_registry, "HookPolicyRegistry")


def _loop_policy():
    from ..contracts import loop_policy

    return exports(loop_policy, "LoopDecision", "LoopState")


def _loop_policy_registry():
    from ..registries import loop_policy_registry

    return exports(loop_policy_registry, "LoopPolicyRegistry")


def _message_merge():
    from ..core.conversation import message_merge

    return exports(message_merge, "max_message_ts_ms", "merge_worker_messages")


def _message_serializer():
    from ..contracts import message_serializer

    return exports(message_serializer, "SerializeContext", "SerializeResult")


def _messages():
    from ..core.conversation import message_content

    return exports(
        message_content,
        "append_text_block",
        "consolidate_messages",
        "content_to_markdown",
        "content_to_text",
        "counts_as_session_input",
        "ensure_content_blocks",
        "extract_reasoning_delta",
        "extract_subagent_quote_meta",
        "extract_team_quote_meta",
        "team_mail_envelope",
        "team_mail_content",
        "unanswered_team_mail",
        "find_turn_index",
        "get_user_round_ranges",
        "group_messages_for_display",
        "make_tool_result_block",
        "messages_to_responses_input",
        "normalize_artifact_items",
        "normalize_message",
        "normalize_tool_call",
        "strip_system_reminder",
        "tools_to_responses",
        "truncate_messages_at",
        "user_turn_id",
        build_api_tool_call="_build_api_tool_call",
        extract_content_for_api="_extract_content_for_api",
        extract_responses_content="_extract_responses_content",
        extract_text_content="_extract_text_content",
        is_hook_injected_team_mail="_is_hook_injected_team_mail",
        is_hook_message="_is_hook_message",
        prune_tool_content_for_api="_prune_tool_content_for_api",
    )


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


def _pipeline():
    from ..core.context import pipeline

    return exports(pipeline, "ContextPipeline")


def _protocol_dispatch():
    from ..core.workers import protocol_dispatch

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


def _run_events():
    from ..core.conversation import events

    return exports(
        events,
        "ERROR",
        "PERMISSION_DECIDED",
        "PERMISSION_REQUESTED",
        "QUESTION_ANSWERED",
        "QUESTION_REQUESTED",
        "RUN_FINISHED",
        "RUN_STOPPED",
        "SESSION_REMOVED",
    )


def _selector_data():
    from ..core.modelmeta import selector_data

    return exports(selector_data, "build_selector_provider_data")


def _serializer_registry():
    from ..registries import serializer_registry

    return exports(serializer_registry, "SerializerRegistry")


def _session_events():
    from .. import session_events

    return exports(
        session_events, "command_listener", "context_messages", "listeners", "invoke", "valid"
    )


def _session_hooks():
    from ..core.conversation import backend

    return exports(
        backend,
        "get_session_storage",
        "reload_global_hooks",
        format_hook_output="_format_hook_output",
        inject_hook_to_session="_inject_hook_to_session",
        put_hook_message="_put_hook_message",
    )


def _session_reference():
    from ..core.context import session_reference

    return exports(session_reference, "build_referenced_context")


def _stream_sink():
    from ..contracts import stream_sink

    return exports(stream_sink, "SinkContext", "StreamEvent", "StreamInterruptedError")


def _stream_sink_registry():
    from ..registries import stream_sink_registry

    return exports(stream_sink_registry, "StreamSinkRegistry")


def _stream_validation():
    from ..contracts import stream_validation

    return exports(stream_validation, "require_stream_finish")


def _subagent():
    from ..contracts import subagent

    return exports(
        subagent, "MODEL_TIERS", "model_profile_parameter", "model_tier_parameter", "normalize_model_profiles"
    )


def _subagent_executor_registry():
    from ..registries import subagent_executor_registry

    return exports(subagent_executor_registry, "SubAgentExecutorRegistry", "create_executor")


def _subagent_worker():
    from ..core.workers import subagent_worker

    return exports(subagent_worker, "ExternalSubAgentExecutor", "SubAgentExecutor", "visible_reply")


def _tool_prune():
    from ..core.context import tool_prune

    return exports(tool_prune, "prune_tool_result", "resolve_tool_result_max_len")


def _transport_registry():
    from ..registries import transport_registry

    return exports(transport_registry, "TransportRegistry")


def _usage():
    from ..core.context import usage

    return exports(usage, "snapshot_usage_for_hooks")


def _provider_models():
    from ..core.modelmeta import provider_models

    return exports(provider_models, "is_text_chat_model", "filter_fetched_models", "fetch_provider_models")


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


def register(services):
    services.interface("provider_catalog", _provider_catalog)
    services.interface("model_selection", _model_selection)
    services.interface("provider_models", _provider_models)
    services.provide("agents", _agents)
    services.provide("commands", _commands)
    services.provide("memory", _memory)
    services.provide("model_refresh", _model_refresh)
    services.interface("action_queue", _action_queue)
    services.interface("activity_feed", _activity_feed)
    services.interface("agent_policy", _agent_policy)
    services.interface("approval_review", _approval_review)
    services.interface("budget", _budget)
    services.interface("builtin_commands", _builtin_commands)
    services.interface("builtin_fallback", _builtin_fallback)
    services.interface("cache_usage", _cache_usage)
    services.interface("chat_engine", _chat_engine)
    services.interface("chat_session", _chat_session)
    services.interface("chat_worker", _chat_worker)
    services.interface("command_parser", _command_parser)
    services.interface("completion", _completion)
    services.interface("context", _context)
    services.interface("context_activity", _context_activity)
    services.interface("context_policy", _context_policy)
    services.interface("context_policy_registry", _context_policy_registry)
    services.interface("context_editor", _context_editor)
    services.provide("transport_choices", _transport_choices)
    services.provide("register_executor", _register_executor)
    services.provide("remove_executors", _remove_executors)
    services.interface("context_settings", _context_settings)
    services.interface("conversation_activity", _conversation_activity)
    services.interface("dialogue_engine", _dialogue_engine)
    services.interface("engine_registry", _engine_registry)
    services.interface("agent_runtime", _agent_runtime)
    services.interface("agent_runtimes", _agent_runtimes)
    services.interface("hook_events", _hook_events)
    services.interface("hook_policy", _hook_policy)
    services.interface("hook_policy_registry", _hook_policy_registry)
    services.interface("loop_policy", _loop_policy)
    services.interface("loop_policy_registry", _loop_policy_registry)
    services.interface("message_merge", _message_merge)
    services.interface("message_serializer", _message_serializer)
    services.interface("messages", _messages)
    services.interface("model_adapter", _model_adapter)
    services.interface("model_adapter_registry", _model_adapter_registry)
    services.interface("model_catalog", _model_catalog)
    services.interface("model_declarations", _model_declarations)
    services.interface("model_discovery", _model_discovery)
    services.interface("model_meta", _model_meta)
    services.interface("model_metadata", _model_metadata)
    services.interface("pipeline", _pipeline)
    services.interface("protocol_dispatch", _protocol_dispatch)
    services.interface("provider_loader", _provider_loader)
    services.interface("provider_profiles", _provider_profiles)
    services.interface("provider_registry", _provider_registry)
    services.interface("provider_save_plan", _provider_save_plan)
    services.interface("request_control", _request_control)
    services.interface("run_events", _run_events)
    services.interface("selector_data", _selector_data)
    services.interface("serializer_registry", _serializer_registry)
    services.interface("session_events", _session_events)
    services.interface("session_hooks", _session_hooks)
    services.interface("session_reference", _session_reference)
    services.interface("stream_sink", _stream_sink)
    services.interface("stream_sink_registry", _stream_sink_registry)
    services.interface("stream_validation", _stream_validation)
    services.interface("subagent", _subagent)
    services.interface("subagent_executor_registry", _subagent_executor_registry)
    services.interface("subagent_worker", _subagent_worker)
    services.interface("tool_prune", _tool_prune)
    services.interface("transport_registry", _transport_registry)
    services.interface("usage", _usage)
