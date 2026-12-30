"""本插件发布的进程内接口。实现按需加载，跨插件只能取得逐项列出的成员。"""

from drifox_zero.application import exports


def _host_service(*args, **kwargs):
    from ..host import PluginHostService

    return PluginHostService.get_instance(*args, **kwargs)


def _builtin_reloaders():
    from .. import builtin_reloaders

    return exports(builtin_reloaders, "register_builtin_reloaders")


def _capabilities():
    from ..capabilities import resolve

    return exports(
        resolve,
        "active_main_widget",
        "caps_for",
        "capability_help",
        "declared_for",
        "forget_host",
        "host_alive",
        "note_host",
        "pool_for",
        "service_caller",
        "session_listener_grants",
        caller_target="_caller_target",
        plugin_hosts="_plugin_hosts",
        pool_for_caller="_pool_for_caller",
    )


def _code_cache():
    from ..loaders import _code_cache

    return exports(_code_cache, "get_code", "schedule_flush")


def _component_items():
    from .. import component_items

    return exports(
        component_items,
        "ComponentItem",
        "build_item_index",
        "invalidate_item_index",
        "list_component_items",
        "supports_items",
    )


def _components():
    from ..loaders import runtime_component_loader

    return exports(
        runtime_component_loader,
        "ensure_runtime_watcher",
        "warmup_component",
        "warmup_runtime_components",
        is_item_enabled="_is_item_enabled",
        persistent_loader="_persistent_loader",
    )


def _contribution_registry():
    from ..registries import contribution_registry

    return exports(contribution_registry, "ContributionRegistry")


def _host():
    from .. import host

    return exports(host, "PluginHostService", "resume_plugin_watcher", "run_on_main_thread", "suppress_plugin_watcher")


def _permission_review():
    from ..capabilities import permission_review

    return exports(permission_review, "review_manifest_permissions", "footprint", "grant_issue", "grant_changes")


def _plugin_config():
    from ..contracts import plugin_config

    return exports(plugin_config, "PluginConfigValues")


def _config_schemas():
    from . import desktop_plugins

    return exports(desktop_plugins, "list_schemas", get="get_schema")


def _plugin_config_registry():
    from ..registries import plugin_config_registry

    return exports(plugin_config_registry, "PluginConfigRegistry", "get_instance")


def _plugin_config_store():
    from ..managers import plugin_config_store

    return exports(plugin_config_store, "PluginConfigStore")


def _plugin_display():
    from ..contracts import plugin_display

    return exports(plugin_display, "plugin_display_name")


def _plugin_management():
    from ..managers import plugin_manager

    return exports(plugin_manager, "core_plugin_names", "runtime_snapshots", has_tool_register="_has_tool_register")


def _public():
    from .. import public

    return exports(public, "html_escape")


def _roots():
    from ..loaders import _roots

    return exports(
        _roots,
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


def _desktop_runtime():
    from . import desktop_runtime

    return exports(desktop_runtime, "steps", "reload_idle_ms", "prepare_indexes")


def _ui_sources():
    from . import ui_sources

    return exports(
        ui_sources,
        "animation_options",
        "animation_entry",
        "resolve_animation",
        "validate_trial",
        "bundled_exists",
        "studio_resource",
        "theme_paths",
    )


def _ui_startup():
    from . import ui_startup

    return exports(ui_startup, "plan", "load", "hold", "preview", "finish_watcher_baseline", "replay_config_cards")


def _tool_preflight():
    from ..loaders import tool_preflight

    return exports(tool_preflight, "take_child_code", "take_code", "take_tool_code", "split_tool")


def _bind_imports(module, directory):
    from ..loaders.legacy_sdk import bind_imports

    bind_imports(module, directory)


def _ui_catalog():
    from . import desktop_plugins

    return exports(
        desktop_plugins,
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


def _component_switches():
    from . import desktop_plugins

    return exports(
        desktop_plugins,
        "get_enabled_plugins",
        "disabled_keys",
        "disabled_items",
        "is_component_enabled",
        "is_item_enabled",
        "item_filter",
        "set_component_enabled",
        "set_item_enabled",
    )


def _mcp_sources():
    from . import desktop_plugins

    return exports(
        desktop_plugins,
        "is_initialized",
        "get_mcp_servers",
        "add_mcp_server",
        "update_mcp_server",
        "remove_mcp_server",
    )


def _ui_control():
    from . import desktop_plugins

    return exports(
        desktop_plugins,
        "subscribe",
        "on_plugin_component_toggled",
        "on_plugin_item_toggled",
        "retry_plugin",
        "reload_plugin_targeted",
        "watcher_pause",
        "stop",
    )


def register(services):
    services.interface("ui_catalog", _ui_catalog)
    services.interface("component_switches", _component_switches)
    services.interface("mcp_sources", _mcp_sources)
    services.interface("ui_control", _ui_control)
    services.provide("bind_imports", _bind_imports)
    services.provide("host_service", _host_service)
    services.interface("builtin_reloaders", _builtin_reloaders)
    services.interface("capabilities", _capabilities)
    services.interface("code_cache", _code_cache)
    services.interface("component_items", _component_items)
    services.interface("components", _components)
    services.interface("contribution_registry", _contribution_registry)
    services.interface("host", _host)
    services.interface("permission_review", _permission_review)
    services.interface("plugin_config", _plugin_config)
    services.interface("config_schemas", _config_schemas)
    services.interface("plugin_config_registry", _plugin_config_registry)
    services.interface("plugin_config_store", _plugin_config_store)
    services.interface("plugin_display", _plugin_display)
    services.interface("plugin_management", _plugin_management)
    services.interface("public", _public)
    services.interface("roots", _roots)
    services.interface("tool_preflight", _tool_preflight)
    services.interface("desktop_runtime", _desktop_runtime)
    services.interface("ui_startup", _ui_startup)
    services.interface("ui_sources", _ui_sources)
