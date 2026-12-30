"""本插件发布的进程内接口。实现按需加载，跨插件只能取得逐项列出的成员。"""

from drifox_zero.application import exports


def _mcp_clients(*args, **kwargs):
    from ..toolkit.mcp_tools import MCPClientManager

    return MCPClientManager.get_instance(*args, **kwargs)


def _registry(*args, **kwargs):
    from ..toolkit.registry import ToolRegistry

    return ToolRegistry.get_instance(*args, **kwargs)


def _sandbox_config(*args, **kwargs):
    from ..toolkit.sandbox import SandboxConfig

    return SandboxConfig.get_instance(*args, **kwargs)


def _teams(*args, **kwargs):
    from ..team.team_manager import TeamManager

    return TeamManager.get_instance(*args, **kwargs)


def _templates(*args, **kwargs):
    from ..team.template_manager import TemplateManager

    return TemplateManager.get_instance(*args, **kwargs)


def _capability_delivery():
    from ..runtime import capability_delivery

    return exports(capability_delivery, "DeliveryReview", "bind_review", "tool_feedback")


def _capability_embeddings():
    from ..toolkit import capability_embeddings

    return exports(capability_embeddings, "local_sentence_vectors")


def _capability_experience():
    from ..runtime import capability_experience

    return exports(capability_experience, "records")


def _capability_hint():
    from ..runtime import capability_hint

    return exports(capability_hint, "discard", "suggest", "title_job")


def _capability_index():
    from ..toolkit import capability_index

    return exports(capability_index, "CapabilityIndex")


def _capability_learning():
    from ..runtime import capability_learning

    return exports(capability_learning, "bind_task")


def _capability_management():
    from ..runtime import capability_management

    return exports(capability_management, "manual_override", "set_management_enabled")


def _capability_quality():
    from ..runtime import capability_quality

    return exports(capability_quality, "deliver", "take_correction")


def _command_runtime():
    from ..toolkit import command_runtime

    return exports(
        command_runtime,
        "create_quota_job",
        prepare_windows_encoding="_prepare_windows_encoding",
        smart_decode="_smart_decode",
    )


def _command_safety():
    from ..toolkit import command_safety

    return exports(command_safety, "classify_command", "needs_shell", "run_safe", "run_with_shell")


def _delivery_evidence():
    from ..runtime import delivery_evidence

    return exports(delivery_evidence, "DELIVERY_REASONS", "TurnEvidence")


def _executors():
    from ..execution import tool_executor

    return exports(tool_executor, "ToolExecutor")


def _explicit_reads():
    from ..execution import explicit_reads

    return exports(explicit_reads, "queue_reads", "verified_readback", "compound_paths", "test_invocation")


def _facets():
    from ..capabilities import facets

    return exports(facets, "build_facet")


def _invocations():
    from ..execution import execution_context

    return exports(execution_context, "activate_tool_context", "get_active_tool_context")


def _local_mcp_gateway():
    from ..runtime import local_mcp_gateway

    return exports(local_mcp_gateway, "get_gateway")


def _lsp_settings():
    from ..lsp.lsp_manager import get_lsp_manager

    return exports(get_lsp_manager(), "server_status", "install_hint", "approve_pending", "shutdown")


def _lsp_manager():
    from ..lsp import lsp_manager

    return exports(lsp_manager, "get_lsp_manager")


def _mcp():
    from ..toolkit import mcp_tools

    return exports(mcp_tools, "MCPClientManager", "MCPState", "discover_and_merge", "get_credential", "set_credential")


def _mcp_lsp_safety():
    from ..execution import mcp_lsp_safety

    return exports(
        mcp_lsp_safety,
        "config_hash",
        "confirm_by_key",
        "derive_gate_key",
        "is_pending_confirm_by_key",
        "is_session_denied",
        "server_key",
    )


def _mcp_recovery():
    from ..toolkit import mcp_recovery

    return exports(mcp_recovery, "key_page")


def _mcp_sdk_bootstrap():
    from ..runtime import mcp_sdk_bootstrap

    return exports(mcp_sdk_bootstrap, "mark_deps_ready", "mcp_sdk_available", "start_warmup", "wait_warmup")


def _nested_calls():
    from ..execution import nested_calls

    return exports(nested_calls, "NestedCalls")


def _plugin_tool_loader():
    from ..loaders import plugin_tool_loader

    return exports(plugin_tool_loader, "startup_steps", "registered_plugins", "align_enabled", "change_plugin")


def _subscribe_reloads(callback):
    from ..loaders.plugin_tool_loader import subscribe_reloads

    return subscribe_reloads(callback)


def _process_job():
    from ..toolkit import process_job

    return exports(process_job, "ProcessJob")


def _process_registry():
    from ..capabilities import process_registry

    return exports(process_registry, "ProcessRegistry")


def _results():
    from ..toolkit import result

    return exports(result, "ToolResult", "as_image_list")


def _security_settings():
    from ..toolkit import security_settings

    return exports(
        security_settings, "set_execution_mode", "set_approval", "snapshot_dir", "snapshot_stats", "clear_snapshots"
    )


def _sandbox():
    from ..toolkit import sandbox

    return exports(
        sandbox,
        "check_restricted_write",
        "delete_exempt",
        "delete_targets",
        "executor_sandbox_verdict",
        "is_delete_command",
        "is_trash_delete_command",
        "os_sandbox_requested",
        "read_approval_policy",
        "sandbox_backend",
        "sandbox_check_tool",
        "stash_delete_targets_to_trash",
        current_workdir="_current_workdir",
    )


def _schemas():
    from .. import toolkit

    return exports(
        toolkit,
        "compact_tool_schemas",
        "copy_tool_schemas",
        "get_builtin_tools_schema",
        ensure_plugin_tools_loaded="_ensure_plugin_tools_loaded",
    )


def _sdk_tool_registry():
    from .. import sdk_tool_registry

    return exports(sdk_tool_registry, "RegistryProxy", "normalize_tool_name", "tool_registry_api")


def _team_members():
    from ..team import team_manager

    return exports(
        team_manager,
        "TeamManager",
        "check_team_member",
        "member_ident_matches",
        "member_label",
        "session_agent",
        "session_team_meta",
        "set_session_team_meta",
    )


def _template_manager():
    from ..team import template_manager

    return exports(template_manager, "TemplateError", "TemplateManager")


def _template_types():
    from ..team import template_schema

    return exports(template_schema, "Template", "TemplateAgent", "TemplateError")


def _tool_arg_lines():
    from ..execution import tool_arg_lines

    return exports(
        tool_arg_lines,
        "LINE_ESTIMATE_STEP",
        "StreamingLineCounter",
        "build_progress_payload",
        "estimate_parsed_lines",
        "extract_partial_path",
        "should_emit_progress",
    )


def _tool_call_parser():
    from ..execution import tool_call_parser

    return exports(tool_call_parser, "smart_parse_arguments")


def _tool_classifier():
    from ..toolkit import tool_classifier

    return exports(tool_classifier, "DANGER_SAFE", "classify_tool_danger", "get_all_tools", "get_default_toggles")


def _tool_loading():
    from ..toolkit import tool_loading

    return exports(
        tool_loading,
        "can_defer",
        "can_discover",
        "conversation_tools",
        "discovery_rule",
        "fit_tool_budget",
        "pinned_names",
        "project_tools",
    )


def _tool_metadata():
    from ..toolkit import registry

    return exports(registry, "DANGER_DANGEROUS", "DEFAULT_FALLBACK_ICON", "ToolRegistry", "make_summarize_from_preview")


def _tool_names():
    from ..toolkit import tool_name_mapper

    return exports(tool_name_mapper, "ToolNameMapper")


def _tool_permission_controller():
    from ..execution import tool_permission_controller

    return exports(tool_permission_controller, "ToolPermissionController", "resolve_tool_off_policy")


def _tool_result_persister():
    from ..execution import tool_result_persister

    return exports(
        tool_result_persister,
        "ToolResultPersister",
        "is_command_failure",
        "needs_persist",
        HARD_PERSIST_LIMIT="_HARD_PERSIST_LIMIT",
    )


def _tool_selection():
    from ..runtime import tool_selection

    return exports(tool_selection, "MODES", "SelectionAgent", "bind", "model_choices")


def _turn_snapshot():
    from ..execution import turn_snapshot

    return exports(turn_snapshot, "TurnSnapshots")


def _usage_hint():
    from ..toolkit import usage_hint

    return exports(usage_hint, "build_usage_hint")


def register(services):
    services.provide("mcp_clients", _mcp_clients)
    services.provide("registry", _registry)
    services.provide("sandbox_config", _sandbox_config)
    services.provide("teams", _teams)
    services.provide("templates", _templates)
    services.provide("subscribe_reloads", _subscribe_reloads)
    services.interface("capability_delivery", _capability_delivery)
    services.interface("capability_embeddings", _capability_embeddings)
    services.interface("capability_experience", _capability_experience)
    services.interface("capability_hint", _capability_hint)
    services.interface("capability_index", _capability_index)
    services.interface("capability_learning", _capability_learning)
    services.interface("capability_management", _capability_management)
    services.interface("capability_quality", _capability_quality)
    services.interface("command_runtime", _command_runtime)
    services.interface("command_safety", _command_safety)
    services.interface("delivery_evidence", _delivery_evidence)
    services.interface("executors", _executors)
    services.interface("explicit_reads", _explicit_reads)
    services.interface("facets", _facets)
    services.interface("invocations", _invocations)
    services.interface("local_mcp_gateway", _local_mcp_gateway)
    services.interface("lsp_manager", _lsp_manager)
    services.interface("lsp_settings", _lsp_settings)
    services.interface("mcp", _mcp)
    services.interface("mcp_lsp_safety", _mcp_lsp_safety)
    services.interface("mcp_recovery", _mcp_recovery)
    services.interface("mcp_sdk_bootstrap", _mcp_sdk_bootstrap)
    services.interface("nested_calls", _nested_calls)
    services.interface("plugin_tool_loader", _plugin_tool_loader)
    services.interface("process_job", _process_job)
    services.interface("process_registry", _process_registry)
    services.interface("results", _results)
    services.interface("sandbox", _sandbox)
    services.interface("security_settings", _security_settings)
    services.interface("schemas", _schemas)
    services.interface("sdk_tool_registry", _sdk_tool_registry)
    services.interface("team_members", _team_members)
    services.interface("template_manager", _template_manager)
    services.interface("template_types", _template_types)
    services.interface("tool_arg_lines", _tool_arg_lines)
    services.interface("tool_call_parser", _tool_call_parser)
    services.interface("tool_classifier", _tool_classifier)
    services.interface("tool_loading", _tool_loading)
    services.interface("tool_metadata", _tool_metadata)
    services.interface("tool_names", _tool_names)
    services.interface("tool_permission_controller", _tool_permission_controller)
    services.interface("tool_result_persister", _tool_result_persister)
    services.interface("tool_selection", _tool_selection)
    services.interface("turn_snapshot", _turn_snapshot)
    services.interface("usage_hint", _usage_hint)
