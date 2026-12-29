"""Qt 通过声明的查询与操作访问宿主。不向窗口传递管理器、监听器或可写的信号。"""

from . import _manager
from .api import _host_service


def get_schema(name):
    from ..registries.plugin_config_registry import PluginConfigRegistry

    return PluginConfigRegistry.get_instance().get(name)


def list_schemas():
    from ..registries.plugin_config_registry import PluginConfigRegistry

    return PluginConfigRegistry.get_instance().list_schemas()


def is_initialized():
    return _manager().is_initialized()


def is_safe_mode():
    return _manager().is_safe_mode()


def list_plugins():
    return _manager().list_plugins()


def get_enabled_plugins():
    return _manager().get_enabled_plugins()


def get_plugin(name):
    return _manager().get_plugin(name)


def is_enabled(name):
    return _manager().is_enabled(name)


def runtime_snapshot(name):
    return _manager().runtime_snapshot(name)


def runtime_snapshots(plugins):
    return _manager().runtime_snapshots(plugins)


def get_global_hooks_file():
    return _manager().get_global_hooks_file()


def get_skills_with_plugin():
    return _manager().get_skills_with_plugin()


def disabled_keys():
    return _manager().disabled_keys()


def disabled_items(name, component):
    return _manager().disabled_items(name, component)


def is_component_enabled(name, component):
    return _manager().is_component_enabled(name, component)


def item_filter(name, component):
    """单次列表渲染使用同一份不可变状态，回调不保留宿主或插件实例。"""
    manager = _manager()
    enabled = manager.is_component_enabled(name, component)
    disabled = frozenset(manager.disabled_items(name, component))

    def accepts(item):
        return enabled and item not in disabled

    return accepts


def is_item_enabled(name, component, item):
    return _manager().is_item_enabled(name, component, item)


def set_component_enabled(name, component, enabled):
    return _manager().set_component_enabled(name, component, enabled)


def set_item_enabled(name, component, item, enabled):
    return _manager().set_item_enabled(name, component, item, enabled)


def get_mcp_servers():
    return _manager().get_mcp_servers()


def add_mcp_server(name, data):
    return _manager().add_mcp_server(name, data)


def update_mcp_server(name, data):
    return _manager().update_mcp_server(name, data)


def remove_mcp_server(name):
    return _manager().remove_mcp_server(name)


def subscribe(callback):
    """固定原订阅令牌。旧窗口销毁不能误删新一代的同名回调。"""
    channel = _host_service().plugin_changed
    token = channel.connect(callback)

    def release():
        channel.disconnect(token)

    return release


def on_plugin_component_toggled(name, component, enabled):
    return _host_service().on_plugin_component_toggled(name, component, enabled)


def on_plugin_item_toggled(name, component, item, enabled):
    return _host_service().on_plugin_item_toggled(name, component, item, enabled)


def retry_plugin(name):
    return _host_service().retry_plugin(name)


def reload_plugin_targeted(name, action):
    return _host_service().reload_plugin_targeted(name, action=action)


def watcher_pause():
    """安装期间由宿主配对暂停与恢复，前端只持有本次释放操作。"""
    from ..host import resume_plugin_watcher, suppress_plugin_watcher

    suppress_plugin_watcher()
    released = False

    def release():
        nonlocal released
        if not released:
            released = True
            resume_plugin_watcher()

    return release


def stop():
    _host_service().stop()
