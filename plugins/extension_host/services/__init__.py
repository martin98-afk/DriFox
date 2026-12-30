"""DriFox 扩展包的发现、配置和主线程装配。"""


def _manager():
    from ..managers.plugin_manager import PluginManager

    return PluginManager.get_instance()


def _task_limits(plugin):
    """只读当前已发现的插件清单，后台任务查询不创建管理器。"""
    from ..managers.plugin_manager import PluginManager

    manager = PluginManager._instance
    info = manager.get_plugin(plugin) if manager and plugin else None
    manifest = getattr(info, "manifest", None)
    limits = manifest.get("task_limits") if isinstance(manifest, dict) else None
    return dict(limits) if isinstance(limits, dict) else {}


def _host_version():
    from ..dependencies import base_settings

    return base_settings().current_version


def _inspect(*args, **kwargs):
    from ..capabilities.inspection import inspect_plugins

    return inspect_plugins(*args, **kwargs)


def _apply_component_state(name: str, enabled: bool) -> dict:
    """配置已写入后统一装卸所有组件，完成后只广播一次。"""
    from drifox_zero.kernel import KNOWN_COMPONENTS

    from .api import _host_service

    host = _host_service()
    if enabled:
        result = host._reload_single_plugin(name, "__manifest__")
    else:
        pm = _manager()
        plugin = pm.get_plugin(name)
        components = dict(plugin.components or {}) if plugin else {}
        manifest = dict(plugin.manifest) if plugin else None
        result = {key: 0 if key == "agents" else False for key in KNOWN_COMPONENTS}
        host._apply_gate_changes(pm, name)
        host._cleanup_removed_plugin_components(
            name,
            components,
            result,
            tuple(KNOWN_COMPONENTS),
            manifest=manifest,
            plugin_dir=plugin.path if plugin else None,
        )
    host.emit_plugin_changed(result, name, action="enabled" if enabled else "disabled")
    return result


def register_system(services):
    if services.surface == "runtime":
        from .api import register as register_api

        register_api(services)
        services.provide("manager", _manager)
        services.provide("apply_component_state", _apply_component_state)
        services.provide("inspect", _inspect)
        services.provide("task_limits", _task_limits)
        services.provide("host_version", _host_version)
    elif services.surface == "tool":
        services.register("service.extension_host:inspect", lambda _: _inspect)
