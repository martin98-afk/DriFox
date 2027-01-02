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


def component_entries(components):
    """设置卡只读清单：筛选、排序在宿主内完成，不返回 PluginInfo 或路径。"""
    from drifox_zero.kernel import COMPONENT_ORDER

    requested = frozenset(components)
    order = {component: index for index, component in enumerate(COMPONENT_ORDER)}
    entries = []
    for plugin in sorted(_manager().get_enabled_plugins(), key=lambda p: (not p.is_system, p.name.lower())):
        matched = tuple(sorted(
            (name for name, enabled in plugin.components.items() if enabled and name in requested),
            key=lambda name: order.get(name, len(order)),
        ))
        if matched:
            entries.append((plugin.name, plugin.is_system, plugin.description or "", matched))
    return entries


def visible_component_items(plugin, component):
    """把未注册的禁用项补回列表；仅使用宿主选择的根目录，禁止传入路径。"""
    from ..component_items import ComponentItem, list_component_items

    items = list(list_component_items(plugin, component))
    try:
        disabled = _manager().disabled_items(plugin, component)
    except Exception:
        disabled = []
    if disabled:
        have = {item.id for item in items}
        items.extend(ComponentItem(id=name) for name in disabled if name not in have)
        items.sort(key=lambda item: item.id)
    return items


def declared_context_items(plugin):
    """上下文流水线诊断只读已安装插件的声明，不补入已删除的旧禁用条目。"""
    from ..component_items import list_component_items

    return list_component_items(plugin, "context_tiers")


def component_item_hits(keyword, components, disabled_keys):
    """设置页搜索只返回匹配的稳定 ID，不把整个宿主索引交给 Qt。"""
    from ..component_items import build_item_index

    if len(keyword) < 2:
        return {}
    keyword = keyword.lower()
    requested = frozenset(components)
    hits = {}
    for plugin, index in build_item_index().items():
        for component, items in index.items():
            if component not in requested:
                continue
            matched = {item.id for item in items if keyword in
                       f"{item.id} {item.display_label} {item.description}".lower()}
            if matched:
                hits.setdefault(plugin, {})[component] = matched
    # 使用同轮清单携带的不可变禁用集。停用工具不会注册，但仍可找到并恢复。
    for key in disabled_keys:
        if not isinstance(key, str):
            continue
        parts = key.split(":", 2)
        if len(parts) == 3 and parts[1] in requested and keyword in parts[2].lower():
            hits.setdefault(parts[0], {}).setdefault(parts[1], set()).add(parts[2])
    return hits


def supports_items(component):
    from ..component_items import supports_items as supports
    return supports(component)


def invalidate_item_index():
    from ..component_items import invalidate_item_index as invalidate
    invalidate()


def apply_component_toggle(plugin, component, enabled):
    """已确认的设置开关命令；只持久化变化，UI 仍按原生命周期触发热重载。"""
    manager = _manager()
    if manager.is_component_enabled(plugin, component) == enabled:
        return False
    manager.set_component_enabled(plugin, component, enabled)
    return True


def apply_item_toggle(plugin, component, item_id, enabled):
    """统一 Qt/Web 的细项启停规则，返回是否变化及父组件是否连带开启。"""
    manager = _manager()
    if manager.is_item_enabled(plugin, component, item_id) == enabled:
        return False, False
    enabling_parent = enabled and not manager.is_component_enabled(plugin, component)
    if enabling_parent:
        manager.set_component_enabled(plugin, component, True)
    manager.set_item_enabled(plugin, component, item_id, enabled)
    return True, enabling_parent
