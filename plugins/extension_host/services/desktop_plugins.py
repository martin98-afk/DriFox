"""Qt 通过声明的查询与操作访问宿主。不向窗口传递管理器、监听器或可写的信号。"""

from . import _manager
from .api import _host_service
from .ui_sources import review_trial as review_trial
from .mcp_settings import apply_modes as apply_modes, connection_mode as connection_mode, remove_user_server as remove_user_server
from .mcp_settings import save_editor as save_editor, server_description as server_description
from .mcp_settings import source_owner as source_owner, user_source as user_source
from .ui_catalog import command_options as command_options, edit_metadata as edit_metadata, entry_group as entry_group
from .ui_catalog import icon_paths as icon_paths, search_entries as search_entries, ui_entries as ui_entries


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


def switch_rows_v1(plugin, component):
    """Project item identities and effective state together. No executable filters cross the view boundary."""
    accepts = item_filter(plugin, component)
    return [
        {
            "key": f"item:{plugin}:{component}:{item.id}",
            "id": item.id,
            "label": item.display_label,
            "detail": item.description,
            "switch": True,
            "checked": accepts(item.id),
        }
        for item in visible_component_items(plugin, component)
    ]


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


def submit_switch(key, enabled, *, components, defer):
    """一次已确认的设置写入。调度器只收到绑定目标的单次重载和显示所需的回执。"""
    if type(enabled) is not bool or not isinstance(key, str):
        raise ValueError("无效的组件开关")
    parts = key.split(":", 3)
    if not all(parts) or (parts[0], len(parts)) not in {("comp", 3), ("item", 4)}:
        raise ValueError("无效的组件标识")
    _, plugin, component, *items = parts
    if component not in {"tools", "agents", "context_tiers", "budget_resolvers"} or component not in components:
        raise ValueError("当前页面未开放该组件")
    if items:
        changed, parent = apply_item_toggle(plugin, component, items[0], enabled)
    else:
        changed, parent = apply_component_toggle(plugin, component, enabled), False
    if not changed:
        return None
    receipt = {
        "plugin": plugin,
        "component": component,
        "parent_enabled": parent,
        "rebuild": not items or parent,
        "refresh_children": bool(items) or enabled,
    }
    used = False

    def finish():
        nonlocal used
        if used:
            return {}
        used = True
        try:
            # 同一帧内连续切换时，已被后续写入覆盖的请求不能卸载当前启用的组件。
            if items:
                if is_item_enabled(plugin, component, items[0]) != enabled:
                    return {}
                return on_plugin_item_toggled(plugin, component, items[0], enabled)
            if is_component_enabled(plugin, component) != enabled:
                return {}
            return on_plugin_component_toggled(plugin, component, enabled)
        finally:
            invalidate_item_index()

    defer(finish, receipt.copy())
    return receipt


def switch_v1(key, enabled, *, components, observe=None):
    """Commit a scoped switch, then let the host schedule its own one-shot reload.

    The transport can deliver progress to a local observer. No handler or
    manager escapes in the receipt, and a disconnected view cannot cancel a save.
    """
    from loguru import logger

    from ..dependencies import dispatch

    def schedule(finish, receipt):
        receipt["version"] = 1

        def notify(state):
            if observe is not None:
                try:
                    observe(dict(receipt, state=state))
                except Exception:
                    logger.exception("组件开关回执未能送达")

        def run():
            notify("reloading")
            try:
                result = finish()
                applied = any(result.values()) if isinstance(result, dict) else bool(result)
            except Exception:
                logger.exception("组件开关已保存，重载失败")
                notify("failed")
            else:
                notify("applied" if applied else "unchanged")

        dispatch.post(run)

    if observe is not None and not callable(observe):
        raise ValueError("无效的开关回执接收者")
    receipt = submit_switch(key, enabled, components=components, defer=schedule)
    return dict(receipt, version=1, state="queued") if receipt else None


def component_state(name, component, registered_count):
    enabled = is_component_enabled(name, component)
    side_effect_only = component == "tools" and enabled and not registered_count and not disabled_items(name, component)
    return enabled, side_effect_only


def context_labels():
    from .settings_ui import manifest_label

    labels = {}
    for info in list_plugins():
        title = manifest_label(info.manifest)
        labels[info.name] = title if title and title != info.name else "扩展插件"
    return labels


def missing_context_modules(registered_sources, registered_tiers, labels):
    """按稳定 ID、声明来源及同插件标签核对未注册或冲突的上下文层。"""
    modules = []
    for plugin in list_plugins():
        if not plugin.has_component("context_tiers"):
            continue
        disabled = set(disabled_items(plugin.name, "context_tiers"))
        for item in declared_context_items(plugin.name):
            plugin_source = f"plugin:{plugin.name}"
            registered_source = registered_sources.get(item.id, "")
            if registered_source == plugin_source:
                continue
            # 组件项 id 是文件名 stem，注册 id 是 tier 类属性（如 tool_shape.py → tool_result_shape）。
            # 按同插件已注册 tier 的 label 兜底识别，避免把已注册层误报为未注册。
            item_label = (item.label or "").split("·")[-1].strip()
            if item_label and any(
                registered_sources.get(tier_id) == plugin_source
                and tier == item_label
                for tier_id, tier in registered_tiers.items()
            ):
                continue
            if not is_enabled(plugin.name):
                status = "所属插件未启用"
            elif plugin.load_blocked:
                reason = (plugin.deps_conflict_reason or plugin.plugin_deps_reason or
                          plugin.version_reason or plugin.api_reason or "当前环境无法加载")
                status = f"插件加载受阻 · {reason}"
            elif not is_component_enabled(plugin.name, "context_tiers"):
                status = "上下文处理层组件已停用"
            elif item.id in disabled:
                status = "此处理模块已停用"
            elif registered_source:
                owner = labels.get(registered_source.removeprefix("plugin:"), "扩展插件")
                status = f"模块 ID 冲突 · 当前由「{owner}」提供"
            else:
                status = "插件已启用，但处理层未注册"
            if registered_source and registered_source != plugin_source and "ID 冲突" not in status:
                owner = labels.get(registered_source.removeprefix("plugin:"), "扩展插件")
                status += f" · ID 冲突，当前由「{owner}」提供"
            modules.append({
                "id": item.id,
                "label": item.display_label,
                "description": item.description or "启用并加载后可查看处理阶段",
                "active": False,
                "enabled": False,
                "can_add": False,
                "selected": False,
                "status": status,
                "source_label": labels.get(plugin.name, "扩展插件"),
                "registered": False,
            })
    return modules


def reload_outcome(name):
    """按实际生效版本归类。不向窗口转发原始错误和运行对象。"""
    from drifox_zero.loaders.live_source import reload_status

    components = (runtime_snapshot(name) or {}).get("components", {})
    states = {components.get(key) for key in ("services", "ui")}
    receipt = reload_status(name)
    if "failed" in states:
        return "failed", {}
    if receipt.get("state") == "partial" and receipt.get("pending"):
        return "partial", {key: list(receipt.get(key, ())) for key in ("applied", "pending")}
    if "retained" in states or receipt.get("state") == "retained" or receipt.get("error_type"):
        return "retained", {k: receipt.get(k) for k in ("file", "line", "reason_detail", "reason", "symbol")}
    return "current", {}
