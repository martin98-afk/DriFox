"""本插件发布的进程内接口。实现按需加载，跨插件只能取得逐项列出的成员。"""

from drifox_zero.application import exports


def _host_service(*args, **kwargs):
    from ..host import PluginHostService

    return PluginHostService.get_instance(*args, **kwargs)


def _config_schemas():
    from . import desktop_plugins

    return exports(desktop_plugins, "list_schemas", get="get_schema")


def _plugin_management():
    from ..managers import plugin_manager

    return exports(
        plugin_manager, "core_plugin_names", "runtime_snapshots", "merge_mcp_modes", has_tool_register="_has_tool_register"
    )


def _bind_imports(module, directory):
    from ..loaders.legacy_sdk import bind_imports

    bind_imports(module, directory)


def register(services):
    publish_module = services.local_interfaces(register)
    publish_module(
        "ui_catalog",
        ".desktop_plugins",
        "ui_entries",
        "command_options",
        "entry_group",
        "icon_paths",
        "search_entries",
        "edit_metadata",
        "list_plugins",
        "get_plugin",
        "is_enabled",
        "get_enabled_plugins",
        "is_initialized",
        "is_safe_mode",
        "runtime_snapshot",
        "runtime_snapshots",
        "get_global_hooks_file",
        "get_skills_with_plugin",
        "is_component_enabled",
        "disabled_items",
    )
    publish_module(
        "ui_settings",
        ".settings_ui",
        "form_description_v1", "local_form_values_v1", "local_form_action", "save_local_control_v1",
        "matches_local_field",
        "retry_failed_v1", "search_versions_v1",
        "directory_v1", "layout_allowed_v1", "navigation_v1", "entry_group_v1", "command_options_v1", "edit_metadata_v1",
        "discover_skills", "command_catalog_v1", "skill_detail_v1", "hooks_file", "save_server_key",
        "schema_for", "schemas", "config_status", "form_values", "save_form_field",
        "public_value", "save_public_fields", "pipeline_groups", "pipeline_values", "save_pipeline_fields",
        "plugin_label", "manifest_label", "skill_display", "catalogue", "icon_paths",
        "runtime_overview", "runtime_detail",
        "preferences", "assistant_keys", "assistant_row", "save_assistant",
    )
    publish_module(
        "component_switches",
        ".desktop_plugins",
        "component_entries",
        "visible_component_items", "switch_rows_v1",
        "declared_context_items",
        "component_item_hits",
        "supports_items",
        "invalidate_item_index",
        "disabled_keys",
        "disabled_items",
        "is_component_enabled",
        "is_item_enabled",
        "item_filter",
        "switch_v1",
        "component_state",
        "context_labels",
        "missing_context_modules",
        "apply_component_toggle",
        "apply_item_toggle",
    )
    publish_module(
        "mcp_sources",
        ".desktop_plugins",
        "is_initialized",
        "get_mcp_servers",
        "source_owner",
        "user_source",
        "server_description",
        "connection_mode",
        "save_editor",
        "apply_modes",
        "remove_user_server",
        "add_mcp_server",
        "update_mcp_server",
        "remove_mcp_server",
    )
    publish_module(
        "ui_control",
        ".desktop_plugins",
        "subscribe",
        "on_plugin_component_toggled",
        "on_plugin_item_toggled",
        "retry_plugin",
        "review_trial",
        "reload_outcome",
        "reload_plugin_targeted",
        "watcher_pause",
        "stop",
    )
    services.provide("bind_imports", _bind_imports)
    services.provide("host_service", _host_service)
    publish_module("builtin_reloaders", "..builtin_reloaders", "register_builtin_reloaders")
    publish_module(
        "capabilities",
        "..capabilities.resolve",
        "active_main_widget",
        "caps_for",
        "capability_help",
        "declared_for",
        "forget_host",
        "release_window_bindings",
        "host_alive",
        "note_host",
        "pool_for",
        "service_caller",
        "session_listener_grants",
        caller_target="_caller_target",
        plugin_hosts="_plugin_hosts",
        pool_for_caller="_pool_for_caller",
    )
    publish_module("code_cache", "..loaders._code_cache", "get_code", "schedule_flush")
    publish_module(
        "component_items",
        "..component_items",
        "ComponentItem",
        "build_item_index",
        "invalidate_item_index",
        "list_component_items",
        "supports_items",
    )
    publish_module(
        "components",
        "..loaders.runtime_component_loader",
        "ensure_runtime_watcher",
        "warmup_component",
        "warmup_runtime_components",
        is_item_enabled="_is_item_enabled",
        persistent_loader="_persistent_loader",
    )
    publish_module("contribution_registry", "..registries.contribution_registry", "ContributionRegistry")
    publish_module(
        "host", "..host", "PluginHostService", "resume_plugin_watcher", "run_on_main_thread", "suppress_plugin_watcher"
    )
    publish_module(
        "permission_review",
        "..capabilities.permission_review",
        "review_manifest_permissions",
        "footprint",
        "grant_issue",
        "grant_changes",
    )
    publish_module("plugin_config", "..contracts.plugin_config", "PluginConfigValues")
    services.interface("config_schemas", _config_schemas)
    publish_module(
        "plugin_config_registry", "..registries.plugin_config_registry", "PluginConfigRegistry", "get_instance"
    )
    publish_module("plugin_config_store", "..managers.plugin_config_store", "PluginConfigStore")
    publish_module("plugin_display", "..contracts.plugin_display", "plugin_display_name")
    services.interface("plugin_management", _plugin_management)
    publish_module("public", "..public", "html_escape")
    publish_module(
        "roots",
        "..loaders._roots",
        "plugin_roots",
        ROOT_KIND_PRIORITY="_ROOT_KIND_PRIORITY",
        ROOT_KIND_SYSTEM="_ROOT_KIND_SYSTEM",
        ROOT_KIND_USER="_ROOT_KIND_USER",
        is_plugin_load_blocked="_is_plugin_load_blocked",
        is_selected_plugin_dir="_is_selected_plugin_dir",
        load_roots="_plugin_roots",
        ordered_plugin_dirs="_ordered_plugin_dirs",
        root_kind="_root_kind",
    )
    publish_module(
        "tool_preflight", "..loaders.tool_preflight", "take_child_code", "take_code", "take_tool_code", "split_tool"
    )
    publish_module(
        "desktop_runtime", ".desktop_runtime", "steps", "reload_idle_ms", "prepare_indexes",
        "subscribe_changes_v1", "stop", "reload_status_v1",
    )
    publish_module(
        "ui_startup", ".ui_startup", "plan", "load", "hold", "preview", "finish_watcher_baseline", "replay_config_cards",
        "mount_plan", "bind_ui_module", "compile_child", "compile_entry",
    )
    publish_module(
        "ui_sources",
        ".ui_sources",
        "animation_options",
        "animation_entry",
        "resolve_animation",
        "validate_trial",
        "trial_files",
        "copy_installed",
        "check_installed",
        "name_taken",
        "snapshot",
        "review_trial",
        "bundled_exists",
        "studio_resource",
        "theme_paths",
    )
