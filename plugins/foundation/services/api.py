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


def _ca_bundle():
    from ..utils import ca_bundle

    return exports(ca_bundle, "ensure_ca_bundle")


def _configuration():
    from ..utils import config

    return exports(config, "DEFAULT_DARK_THEME", "DEFAULT_LIGHT_THEME", "Settings", "update_theme_options")


def _constants():
    from .. import constants

    return exports(
        constants,
        "IMAGE_EXTENSIONS",
        "MAX_SESSION_CARD_CACHE_SIZE",
        "MODEL_LEVEL_KEYS",
        "PARAM_SCHEMA",
        "PROVIDER_MANAGED_KEYS",
        "get_merged_provider_models",
        "provider_default_config",
        "provider_quota_exclude_keys",
    )


def _crash_handler():
    from ..infra import crash_handler

    return exports(crash_handler, "install_crash_handler", "report_pending_crashes")


def _deferred_task_queue():
    from ..infra import deferred_task_queue

    return exports(deferred_task_queue, "DeferredTaskQueue")


def _events():
    from ..infra import ui_event_bus

    return exports(
        ui_event_bus,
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


def _execution():
    from ..capabilities import execution

    return exports(execution, "shutdown_tasks")


def _file_operation_recorder():
    from ..utils import file_operation_recorder

    return exports(file_operation_recorder, "FileOperationRecorder", "cleanup_backups_partitioned")


def _git_worktree():
    from ..utils import git_worktree

    return exports(git_worktree, "GitWorktreeDetector", "WorktreeInfo", run_git="_run_git")


def _http_client():
    from ..utils import http_client

    return exports(http_client, "build_openai_client", "chat_completion_text")


def _identities():
    from ..infra import message_identity

    return exports(
        message_identity,
        "BUILTIN_AVATAR_DRIFOX",
        "BUILTIN_AVATAR_PREFIX",
        "MessageIdentity",
        "clear_cache",
        "resolve_for_message",
        "resolve_identity",
        "team_mail_sender",
    )


def _info_bar_guard():
    from ..utils import info_bar_guard

    return exports(info_bar_guard, "install_guard", "post_to_main")


def _logging_setup():
    from ..infra import logging_setup

    return exports(logging_setup, "setup_logging")


def _main_thread_watchdog():
    from ..utils import main_thread_watchdog

    return exports(main_thread_watchdog, "install_watchdog", "resume_reporting", "suspend_reporting")


def _memory_governor():
    from ..infra import memory_governor

    return exports(
        memory_governor,
        "adjust_rendered_pages",
        "effective_render_quota",
        "enforce_renderer_pressure_for_windows",
        "freeze_startup_objects",
        MAX_GLOBAL_RENDERED_PAGES="_MAX_GLOBAL_RENDERED_PAGES",
        MAX_RENDERED_CARDS="_MAX_RENDERED_CARDS",
        MIN_RENDERED_CARDS_PER_WINDOW="_MIN_RENDERED_CARDS_PER_WINDOW",
        MIN_RENDERED_CARDS_PER_WINDOW_FLOOR="_MIN_RENDERED_CARDS_PER_WINDOW_FLOOR",
        cleanup_global_lru_caches="_cleanup_global_lru_caches",
        compact_process_heap_after_cleanup="_compact_process_heap_after_cleanup",
        global_rendered_pages="_global_rendered_pages",
        is_sip_deleted="_is_sip_deleted",
    )


def _model_http():
    from ..utils import model_http

    return exports(model_http, "build_model_http_client")


def _paths():
    from ..utils import app_paths

    return exports(
        app_paths, "get_app_data_dir", "get_default_workspaces_dir", "normalize_workspace_paths", "workspace_labels"
    )


def _perf_jsonl():
    from ..infra.telemetry import perf_jsonl

    return exports(perf_jsonl, "append_event", "env_flag")


def _perf_probe():
    from ..infra.telemetry import perf_probe

    return exports(perf_probe, "record_span", "start_mem_sampler")


def _project_changed():
    from ..infra import project_changed

    return exports(project_changed, "dispatch_project_changed", "is_active_window")


def _project_meta():
    from ..utils import project_meta

    return exports(
        project_meta,
        "extract_project_initials",
        "get_project_color",
        "invalidate_color_cache",
        alpha_tint="_alpha_tint",
    )


def _qframelesswindow_compat():
    from ..infra import qframelesswindow_compat

    return exports(qframelesswindow_compat, "patch_qframelesswindow_mac")


def _resources():
    from ..utils import utils

    return exports(
        utils,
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


def _restart():
    from ..utils import app_restart

    return exports(app_restart, "restart_application")


def _rss_sampler():
    from ..infra import rss_sampler

    return exports(rss_sampler, "rss_sampler")


def _safe_mode():
    from ..utils import safe_mode

    return exports(safe_mode, "SAFE_MODE_FLAG", "is_safe_mode")


def _scene_pixmap_cache():
    from ..infra import scene_pixmap_cache

    return exports(scene_pixmap_cache, "scene_pixmap_cache")


def _secret_store():
    from ..utils import secret_store

    return exports(
        secret_store,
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


def _single_instance():
    from ..infra import single_instance

    return exports(single_instance, "SingleInstanceGuard")


def _startup():
    from ..infra.telemetry import startup

    return exports(startup, "start_gc_tracer", "start_thread_dumper")


def _startup_idle():
    from ..infra import startup_idle

    return exports(startup_idle, "StartupFreezeTimer")


def _startup_manager():
    from ..utils import startup_manager

    return exports(
        startup_manager,
        "AutoStartCancelled",
        "build_startup_command",
        "get_registered_command",
        "maybe_handle_startup_helper",
        "request_auto_start_update",
        "sync_auto_start_from_config",
    )


def _startup_probe():
    from ..utils import _startup_probe

    return exports(_startup_probe, "dump", "footprint_mb", "mark", "trace_enabled")


def _state():
    from ..utils import app_state

    return exports(app_state, "get", "set")


def _terminal_launcher():
    from ..utils import terminal_launcher

    return exports(terminal_launcher, "launch_in_terminal")


def _tokens():
    from ..infra import token_estimator

    return exports(
        token_estimator,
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


def _ui_callback_watchdog():
    from ..infra import ui_callback_watchdog

    return exports(ui_callback_watchdog, "timed_ui_callback", "wrap_ui_callback")


def _update_proxy():
    from ..utils import update_proxy

    return exports(update_proxy, "MODE_DIRECT", "MODE_PREFIX", "rewrite_url", "test_connection", "validate")


def _veh_minidump():
    import sys
    from types import SimpleNamespace

    def install():
        if sys.platform == "win32":
            from ..utils import veh_minidump

            veh_minidump.install()

    return exports(SimpleNamespace(install=install), "install")


def _dispatch():
    from ..infra import dispatch

    return exports(dispatch, "Event", "Timer", "Worker", "TaskPool", "tasks", "post", "wait_for", "call_later",
                   "is_owner_thread", "attach", "alive", "frontend_attached")


def _config_items():
    from ..utils import config_items

    return exports(config_items, "THEME_GROUP", "Theme", "ConfigValidator", "OptionsValidator", "BoolValidator", "RangeValidator", "ConfigSerializer", "EnumSerializer", "ConfigItem", "OptionsConfigItem", "RangeConfigItem", "QConfig", "qconfig", "NOTIFICATION_SOUNDS")


def register(services):
    services.interface("config_items", _config_items)
    services.interface("dispatch", _dispatch)
    services.provide("event_bus", _event_bus)
    services.provide("settings", _settings)
    services.provide("usage", _usage)
    services.interface("ca_bundle", _ca_bundle)
    services.interface("configuration", _configuration)
    services.interface("constants", _constants)
    services.interface("crash_handler", _crash_handler)
    services.interface("deferred_task_queue", _deferred_task_queue)
    services.interface("events", _events)
    services.interface("execution", _execution)
    services.interface("file_operation_recorder", _file_operation_recorder)
    services.interface("git_worktree", _git_worktree)
    services.interface("http_client", _http_client)
    services.interface("identities", _identities)
    services.interface("info_bar_guard", _info_bar_guard)
    services.interface("logging_setup", _logging_setup)
    services.interface("main_thread_watchdog", _main_thread_watchdog)
    services.interface("memory_governor", _memory_governor)
    services.interface("model_http", _model_http)
    services.interface("paths", _paths)
    services.interface("perf_jsonl", _perf_jsonl)
    services.interface("perf_probe", _perf_probe)
    services.interface("project_changed", _project_changed)
    services.interface("project_meta", _project_meta)
    services.interface("qframelesswindow_compat", _qframelesswindow_compat)
    services.interface("resources", _resources)
    services.interface("restart", _restart)
    services.interface("rss_sampler", _rss_sampler)
    services.interface("safe_mode", _safe_mode)
    services.interface("scene_pixmap_cache", _scene_pixmap_cache)
    services.interface("secret_store", _secret_store)
    services.interface("single_instance", _single_instance)
    services.interface("startup", _startup)
    services.interface("startup_idle", _startup_idle)
    services.interface("startup_manager", _startup_manager)
    services.interface("startup_probe", _startup_probe)
    services.interface("state", _state)
    services.interface("terminal_launcher", _terminal_launcher)
    services.interface("tokens", _tokens)
    services.interface("ui_callback_watchdog", _ui_callback_watchdog)
    services.interface("update_proxy", _update_proxy)
    services.interface("veh_minidump", _veh_minidump)
