"""本插件发布的进程内接口。实现按需加载，跨插件只能取得逐项列出的成员。"""

from drifox_zero.application import exports


def _event_bus(*args, **kwargs):
    from ..infra.ui_event_bus import UIEventBus

    return UIEventBus.get_instance(*args, **kwargs)


def _settings(*args, **kwargs):
    from ..utils.config import Settings

    return Settings.get_instance(*args, **kwargs)


def _usage(*args, **kwargs):
    from ..infra.usage_service import UsageService

    return UsageService.get_instance(*args, **kwargs)


def _log_routes():
    from ..infra.logging_setup import LOG_ROUTES

    return tuple(LOG_ROUTES)


def _veh_minidump():
    import sys
    from types import SimpleNamespace

    def install():
        if sys.platform == "win32":
            from ..utils import veh_minidump

            veh_minidump.install()

    return exports(SimpleNamespace(install=install), "install")


def register(services):
    publish_module = services.local_interfaces(register)
    publish_module(
        "config_items",
        "..utils.config_items",
        "THEME_GROUP",
        "Theme",
        "ConfigValidator",
        "OptionsValidator",
        "BoolValidator",
        "RangeValidator",
        "ConfigSerializer",
        "EnumSerializer",
        "ConfigItem",
        "OptionsConfigItem",
        "RangeConfigItem",
        "QConfig",
        "qconfig",
        "NOTIFICATION_SOUNDS",
    )
    publish_module(
        "dispatch",
        "..infra.dispatch",
        "Event",
        "Timer",
        "Worker",
        "TaskPool",
        "tasks",
        "post",
        "wait_for",
        "call_later",
        "is_owner_thread",
        "attach",
        "alive",
        "watch_destroyed",
        "frontend_attached",
    )
    services.provide("event_bus", _event_bus)
    services.provide("settings", _settings)
    services.provide("usage", _usage)
    publish_module("removed_provider", ".provider_usage", "cleanup_removed")
    publish_module(
        "provider_usage", ".provider_usage", "supports_balance", "request_balance", "request_plan",
        "invalidate", "release", "subscribe_balance", "subscribe_plan",
    )
    publish_module("ca_bundle", "..utils.ca_bundle", "ensure_ca_bundle")
    publish_module(
        "desktop_process",
        "..utils.desktop_process",
        "startup_mode_v1",
        "restart_arguments_v1",
        "prepare_transport",
        "install_native_crash_capture",
        "start_memory_sampling",
        "start_runtime_tracing",
        "start_pressure_monitor",
        "startup_milestone",
        "prepare_log_files",
        "handle_login_startup_helper",
        "reconcile_login_startup",
        "system_preferences_v1",
        "workspace_preference_v1",
        "save_workspace_preference_v1",
        "request_login_startup_v1",
        "renderer_pressure_high",
        "watchdog_block_metrics_enabled",
        "watchdog_latency_metrics_enabled",
        "record_watchdog_block",
        "record_watchdog_latency",
        "renderer_probe_enabled",
        "record_renderer_terminated",
        "record_renderer_pid_change",
    )
    publish_module(
        "theme_options",
        "..utils.config",
        "DEFAULT_DARK_THEME",
        "DEFAULT_LIGHT_THEME",
        "motion_override",
        "update_theme_options",
    )
    publish_module(
        "configuration",
        "..utils.config",
        "DEFAULT_DARK_THEME",
        "DEFAULT_LIGHT_THEME",
        "Settings",
        "update_theme_options",
    )
    publish_module(
        "constants",
        "..constants",
        "IMAGE_EXTENSIONS",
        "MAX_SESSION_CARD_CACHE_SIZE",
        "MODEL_LEVEL_KEYS",
        "PARAM_SCHEMA",
        "PROVIDER_MANAGED_KEYS",
        "get_merged_provider_models",
        "provider_default_config",
        "provider_quota_exclude_keys",
    )
    publish_module("deferred_task_queue", "..infra.deferred_task_queue", "DeferredTaskQueue")
    publish_module(
        "events",
        "..infra.ui_event_bus",
        "EV_CARD_VISIBILITY_CHANGED",
        "EV_COMPOSER_ENTRIES_CHANGED",
        "EV_CONVERSATION_ERROR",
        "EV_PLUGIN_ENTRIES_CHANGED",
        "EV_PROJECT_CHANGED",
        "EV_PROJECT_EXPORTED",
        "EV_SESSION_BOUND",
        "EV_SESSION_EXPORTED",
        "EV_TAB_SWITCHED",
        "EV_TEAM_MEMBERSHIP_CHANGED",
        "EV_THEME_CHANGED",
        "EV_TURN_ENDED",
        "EV_WELCOME_TAB_REFRESHED",
        "EV_WORKBENCH_BADGES_CHANGED",
        "EV_WORKBENCH_TABS_CHANGED",
        "UIEventBus",
    )
    publish_module("execution", "..capabilities.execution", "shutdown_tasks")
    publish_module("file_transaction", "..utils.file_transaction", "exclusive", "replace_bytes")
    publish_module("frontend_compat", "..utils.frontend_compat", "evaluate", "pyqt5_directory")
    publish_module(
        "edit_review", "..utils.edit_review", "read_pair", "diff_sources", "review_changes",
        "file_state", "preview", "preview_state", "backup_info", "toggle_change", "release_pin",
    )
    publish_module(
        "file_operation_recorder",
        "..utils.file_operation_recorder",
        "FileOperationRecorder",
        "cleanup_backups_partitioned",
        "read_snapshot",
        "release_version",
        "continuous_history",
        "backup_info",
        "plan_restore",
        "review_change",
        "file_lock",
    )
    publish_module("git_worktree", "..utils.git_worktree", "GitWorktreeDetector", "WorktreeInfo", run_git="_run_git")
    publish_module(
        "sdk_preload", "..utils.http_client", "preload_openai_resources"
    )
    publish_module(
        "http_client", "..utils.http_client", "build_openai_client", "chat_completion_text", "preload_openai_resources"
    )
    publish_module(
        "identities",
        "..infra.message_identity",
        "BUILTIN_AVATAR_DRIFOX",
        "BUILTIN_AVATAR_PREFIX",
        "MessageIdentity",
        "stamp_missing",
        "clear_cache",
        "resolve_for_message",
        "resolve_identity",
        "team_mail_sender",
    )
    publish_module("info_bar_guard", "..utils.info_bar_guard", "post_to_main")
    services.provide("log_routes", _log_routes)
    publish_module("logging_setup", "..infra.logging_setup", "setup_logging")
    publish_module(
        "memory_governor",
        "..infra.memory_governor",
        compact_process_heap_after_cleanup="_compact_process_heap_after_cleanup",
    )
    publish_module("model_http", "..utils.model_http", "build_model_http_client")
    publish_module("oauth_cache", "..utils.oauth_cache", "OAuthCache")
    publish_module(
        "paths",
        "..utils.app_paths",
        "get_app_data_dir",
        "get_default_workspaces_dir",
        "project_draft_v1",
        "normalize_workspace_paths",
        "workspace_labels",
    )
    publish_module("perf_jsonl", "..infra.telemetry.perf_jsonl", "append_event", "env_flag")
    publish_module("perf_probe", "..infra.telemetry.perf_probe", "record_span", "start_mem_sampler")
    publish_module(
        "project_meta",
        "..utils.project_meta",
        "extract_project_initials",
        "get_project_color",
        "invalidate_color_cache",
        "workspace_branch",
        "workspace_git_labels",
        "registered_worktree_index",
        "session_worktree_node",
        "recover_workspace_location",
        "inside_workspace_roots",
        alpha_tint="_alpha_tint",
    )
    publish_module(
        "resources",
        "..utils.utils",
        "AsyncUpdateChecker",
        "DownloadThread",
        "deserialize_from_json",
        "get_local_skills",
        "get_skill_by_name",
        "invalidate_skills_cache",
        "load_skill",
        "migrate_app_data_if_needed",
        "resolve_path",
        "resource_path",
        "serialize_for_json",
    )
    publish_module("rss_sampler", "..infra.rss_sampler", "rss_sampler")
    publish_module("safe_mode", "..utils.safe_mode", "SAFE_MODE_FLAG", "is_safe_mode")
    publish_module("scene_pixmap_cache", "..infra.scene_pixmap_cache", "scene_pixmap_cache")
    publish_module(
        "secret_preferences", "..utils.secret_preferences", "MODE_KEYRING", "MODE_NONE", "MODE_PASSWORD",
        "available", "mode_state", "claim_unlock_prompt", "unlock", "switch_mode", "change_password",
        "forget_password", "reset_after_confirmation", "purge_removed_provider",
    )
    publish_module(
        "secret_store",
        "..utils.secret_store",
        "MASTER_PASSWORD_ACCOUNT",
        "MODE_KEYRING",
        "MODE_NONE",
        "MODE_PASSWORD",
        "SecretStore",
        "collect_ciphertexts",
        "decrypt_secret",
        "encrypt_secret",
        "is_ciphertext",
        "provider_account",
        "unwrap_secrets",
    )
    publish_module("startup", "..infra.telemetry.startup", "start_gc_tracer", "start_thread_dumper")
    publish_module(
        "startup_manager",
        "..utils.startup_manager",
        "AutoStartCancelled",
        "build_startup_command",
        "get_registered_command",
        "maybe_handle_startup_helper",
        "request_auto_start_update",
        "sync_auto_start_from_config",
    )
    publish_module("startup_probe", "..utils._startup_probe", "dump", "footprint_mb", "mark", "trace_enabled")
    publish_module(
        "state", "..utils.app_state", "get", "set", "last_project", "remember_project", "project_renamed", "project_removed",
    )
    publish_module("temporary_pages", "..utils.temporary_pages", "open_page", "register", "release", "cleanup_orphans")
    publish_module("terminal_launcher", "..utils.terminal_launcher", "launch_in_terminal", "confirm_install")
    publish_module(
        "tokens",
        "..infra.token_estimator",
        "TokenCounter",
        "blend_calibration",
        "clear_session_token_caches",
        "count_messages_tokens",
        "count_tools_tokens",
        "discard_message_tokens",
        "estimate_tokens",
        "per_message_tokens",
        "resolve_calibration",
        get_model_token_ratio="_get_model_token_ratio",
    )
    publish_module(
        "desktop_updates", "..utils.desktop_updates", "preferences", "set_mode", "save_address", "test_address",
        "UpdateChecks", "auto_check_enabled", "set_update_option",
    )
    publish_module(
        "update_proxy",
        "..utils.update_proxy",
        "MODE_DIRECT",
        "MODE_PREFIX",
        "rewrite_url",
        "test_connection",
        "validate",
    )
    services.interface("veh_minidump", _veh_minidump)
