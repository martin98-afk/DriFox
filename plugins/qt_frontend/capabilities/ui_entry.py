"""插件入口只暴露前端明确支持的操作。控件挂载统一由 ui.slots 处理。"""

from dataclasses import dataclass
from types import MappingProxyType


@dataclass(frozen=True, slots=True)
class _SlotHost:
    """只传给能力提供方，插件不持有这个对象。"""

    registry: object
    plugin: str
    views: object


# 全局服务只提供已挂载视图的控制。生命周期和服务发布只给有身份的加载入口。
_CONTROLS = frozenset(
    {
        "open_window",
        "get_open_windows",
        "popout_card",
        "toggle_window",
        "hide_window",
        "close_window",
        "open_workbench_page",
        "get_workbench_page",
        "toggle_floating_card",
        "reveal_floating_card",
        "hide_floating_card_globally",
        "get_floating_card_widget",
        "attach_card_inline_panel",
        "detach_card_inline_panel",
        "chat_window_snapshot",
        "invoke_view_command",
        "view_command_names",
    }
)
_ENTRY_CONTROLS = _CONTROLS | {
    "publish_service",
    "register_sync_directory",
    "register_sync_file",
    "subscribe_event",
    "get_ui_module",
    "list_ui_module_ids",
    "output_mode_choices",
    "get_registered_tag_names",
    "refresh_sidebar_launcher",
    "note_layout_mount",
    "remove_layout_mount",
    "accepts_layout_token",
    "floating_card_instances",
    "discard_orphaned_cards",
}


def _forward(registry, name, scope, plugin):
    # 返回普通函数，避免从绑定方法的 __self__ 取到宿主注册表。
    def call(*args, **kwargs):
        if scope is not None and scope.closed:
            raise PermissionError("插件 UI 作用域已关闭")
        if name in {"register_sync_directory", "register_sync_file", "subscribe_event"}:
            if (args[0] if args else kwargs.get("plugin_name")) != plugin:
                raise PermissionError("不能为其他插件登记资源")
        elif name == "publish_service":
            from drifox_zero.capabilities.catalog import service_owner

            if service_owner(args[0] if args else kwargs.get("cap_id", "")) != plugin:
                raise PermissionError("不能为其他插件发布服务")
        return getattr(registry, name)(*args, **kwargs)

    return call


def _ui_resolver(registry, plugin, views, caps, scope):
    resolved = None

    def resolve(name):
        nonlocal resolved
        if scope.closed:
            raise PermissionError("插件 UI 作用域已关闭")
        if resolved is None:
            from drifox_zero.capabilities.bootstrap import ensure_registered

            ensure_registered("ui")
            if caps.scope_for(plugin, "ui") is not scope:
                raise PermissionError("插件 UI 已换代")
            host = _SlotHost(registry, plugin, views)
            resolved = caps.build_pool(surface="ui", plugin=plugin, host=host)
        return resolved[name]

    return resolve


class UIEntry:
    """只缓存明确授权的操作，不透传注册表属性。原生隔离视图仅有插槽入口。"""

    __slots__ = ("__controls", "__resolve_ui")

    def __init__(self, registry, plugin="", views=None):
        from drifox_zero.capabilities.registry import CapabilityRegistry

        names = _ENTRY_CONTROLS if plugin else _CONTROLS
        scope = None
        self.__resolve_ui = None
        if plugin:
            caps = CapabilityRegistry.get_instance()
            scope = caps.scope_for(plugin, "ui")
            self.__resolve_ui = _ui_resolver(registry, plugin, views, caps, scope)
        self.__controls = MappingProxyType(
            {} if views is not None else {name: _forward(registry, name, scope, plugin) for name in names}
        )

    def __getitem__(self, name):
        if name not in ("ui.slots", "ui.surfaces") or self.__resolve_ui is None:
            raise KeyError(name)
        return self.__resolve_ui(name)

    def __getattr__(self, name):
        try:
            return self.__controls[name]
        except KeyError:
            raise AttributeError(name) from None
