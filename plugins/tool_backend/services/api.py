"""本插件发布的进程内接口。实现按需加载，跨插件只能取得逐项列出的成员。"""

from drifox_zero.application import exports


def _mcp_clients(*args, **kwargs):
    from ..toolkit.mcp_tools import MCPClientManager

    return MCPClientManager.get_instance(*args, **kwargs)


def _catalog():
    from .catalog import catalog

    return catalog


def _desktop_catalog():
    from .catalog import desktop_catalog

    return desktop_catalog


def _settings_action(*args, **kwargs):
    from ..execution.settings_action import run

    return run(*args, **kwargs)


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


def _mcp_settings():
    from .mcp_settings import ConnectionSettings

    return exports(
        ConnectionSettings(),
        "index_v1", "key_page_v1", "catalog_v1", "states_v1", "oauth_v1", "oauth_target_v1",
        "editor_v1", "submit_editor_v1", "submit_remove_v1", "submit_modes_v1",
        "row_v1", "valid_recovery", "credential_owner", "is_authorized", "is_authorizing", "editable", "statuses", "mode",
        "reconnect", "set_enabled", "set_modes", "refresh_authorization",
        "disconnect", "probe", "clear_probe", "resume", "begin_shutdown", "plugin_unloaded",
        "key_page", "settings_usage_snapshot", "MCPState", "get_credential", "set_credential",
    )


def _lsp_settings():
    from ..lsp.lsp_manager import get_lsp_manager

    return exports(get_lsp_manager(), "server_status", "install_hint", "installation_command", "approve_pending", "shutdown")


def _subscribe_reloads(callback):
    from ..loaders.plugin_tool_loader import subscribe_reloads

    return subscribe_reloads(callback)


def _file_changes(action, *args, **kwargs):
    from ..execution.file_changes import invoke

    return invoke(action, *args, **kwargs)


def _team_mail_inject(*args, **kwargs):
    from ..team.delivery import inject_pending

    return inject_pending(*args, **kwargs)


def register(services):
    publish_module = services.local_interfaces(register)
    services.provide("file_changes", _file_changes)
    publish_module("scoped", "..execution.scoped", "available", "Session", "ToolFailure", "workspace_path")
    services.provide("settings_action", _settings_action)
    services.provide("catalog", _catalog)
    services.provide("desktop_catalog", _desktop_catalog)
    services.provide("mcp_clients", _mcp_clients)
    services.provide("registry", _registry)
    services.provide("sandbox_config", _sandbox_config)
    services.provide("teams", _teams)
    services.provide("templates", _templates)
    services.provide("subscribe_reloads", _subscribe_reloads)
    publish_module(
        "capability_delivery",
        "..runtime.capability_delivery",
        "bind_receipts",
        "non_action",
        "is_test_command",
    )
    publish_module("capability_embeddings", "..toolkit.capability_embeddings", "local_sentence_vectors")
    publish_module("capability_index", "..toolkit.capability_index", "CapabilityIndex")
    publish_module(
        "capability_management", "..runtime.capability_management", "manual_override", "set_management_enabled"
    )
    publish_module(
        "command_runtime",
        "..toolkit.command_runtime",
        "create_quota_job",
        prepare_windows_encoding="_prepare_windows_encoding",
        smart_decode="_smart_decode",
    )
    publish_module(
        "command_safety", "..toolkit.command_safety", "classify_command", "needs_shell", "run_safe", "run_with_shell"
    )
    publish_module("delivery_evidence", "..runtime.delivery_evidence", "TurnEvidence")
    publish_module("resources", "..execution.resources", "open_resources")
    publish_module("facets", "..capabilities.facets", "build_facet")
    publish_module("invocations", "..execution.execution_context", "activate_tool_context", "get_active_tool_context")
    publish_module("local_mcp_gateway", "..runtime.local_mcp_gateway", "get_gateway")
    publish_module("lsp_manager", "..lsp.lsp_manager", "get_lsp_manager")
    services.interface("lsp_settings", _lsp_settings)
    services.interface("mcp_settings", _mcp_settings)
    publish_module(
        "mcp",
        "..toolkit.mcp_tools",
        "MCPClientManager",
        "MCPState",
        "discover_and_merge",
        "get_credential",
        "set_credential",
        "settings_reconnect_indices",
        "settings_usage_snapshot",
    )
    publish_module(
        "mcp_lsp_safety",
        "..execution.mcp_lsp_safety",
        "config_hash",
        "confirm_by_key",
        "derive_gate_key",
        "is_pending_confirm_by_key",
        "is_session_denied",
        "server_key",
    )
    publish_module("mcp_recovery", "..toolkit.mcp_recovery", "key_page")
    publish_module(
        "mcp_sdk_bootstrap",
        "..runtime.mcp_sdk_bootstrap",
        "mark_deps_ready",
        "mcp_sdk_available",
        "start_warmup",
        "wait_warmup",
    )
    publish_module(
        "plugin_tool_loader",
        "..loaders.plugin_tool_loader",
        "startup_steps",
        "registered_plugins",
        "align_enabled",
        "change_plugin",
    )
    publish_module("process_job", "..toolkit.process_job", "ProcessJob")
    publish_module("process_registry", "..capabilities.process_registry", "ProcessRegistry")
    publish_module("results", "..toolkit.result", "ToolResult", "as_image_list")
    publish_module(
        "sandbox",
        "..toolkit.sandbox",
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
    publish_module(
        "security_settings",
        "..toolkit.security_settings",
        "security_view",
        "cleanup_backups",
        "change_security",
        "change_rule",
        "update_approval",
        "set_execution_mode",
        "set_approval",
        "snapshot_dir",
        "snapshot_stats",
        "clear_snapshots",
    )
    publish_module(
        "schemas",
        "..toolkit",
        "compact_tool_schemas",
        "copy_tool_schemas",
        "get_builtin_tools_schema",
        ensure_plugin_tools_loaded="_ensure_plugin_tools_loaded",
    )
    publish_module(
        "sdk_tool_registry", "..sdk_tool_registry", "RegistryProxy", "normalize_tool_name", "tool_registry_api"
    )
    publish_module(
        "team_members",
        "..team.team_manager",
        "check_team_member",
        "member_ident_matches",
        "member_label",
        "session_agent",
        "session_team_meta",
        "set_session_team_meta",
    )
    publish_module("team_delivery", "..team.delivery", "attach", "team_view", "management_view")
    services.provide("team_mail_inject", _team_mail_inject)
    publish_module("template_manager", "..team.template_manager", "TemplateError", "TemplateManager")
    publish_module("template_types", "..team.template_schema", "Template", "TemplateAgent", "TemplateError")
    publish_module(
        "tool_arg_lines",
        "..execution.tool_arg_lines",
        "LINE_ESTIMATE_STEP",
        "StreamingLineCounter",
        "build_progress_payload",
        "estimate_parsed_lines",
        "extract_partial_path",
        "should_emit_progress",
    )
    publish_module("tool_call_parser", "..execution.tool_call_parser", "smart_parse_arguments")
    publish_module(
        "tool_classifier",
        "..toolkit.tool_classifier",
        "DANGER_SAFE",
        "classify_tool_danger",
        "get_all_tools",
        "get_default_toggles",
    )
    publish_module(
        "tool_loading",
        "..toolkit.tool_loading",
        "can_defer",
        "can_discover",
        "conversation_tools",
        "fit_tool_budget",
        "pinned_names",
        "project_tools",
    )
    publish_module(
        "tool_metadata",
        "..toolkit.registry",
        "DANGER_DANGEROUS",
        "DEFAULT_FALLBACK_ICON",
        "make_summarize_from_preview",
    )
    publish_module("tool_names", "..toolkit.tool_name_mapper", "ToolNameMapper")
    publish_module(
        "tool_permission_controller",
        "..execution.tool_permission_controller",
        "ToolPermissionController",
        "resolve_tool_off_policy",
    )
    publish_module(
        "tool_result_persister",
        "..execution.tool_result_persister",
        "ToolResultPersister",
        "load_tool_json",
        "is_command_failure",
        "needs_persist",
        HARD_PERSIST_LIMIT="_HARD_PERSIST_LIMIT",
    )
    publish_module("turn_snapshot", "..execution.turn_snapshot", "TurnSnapshots")
    publish_module("usage_hint", "..toolkit.usage_hint", "build_usage_hint")
