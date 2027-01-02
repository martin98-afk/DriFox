"""Qt 提供的 ui.slots。插件只接触槽位描述与注册操作，宿主维护索引和生命周期。"""

from __future__ import annotations

import inspect
from dataclasses import dataclass
from functools import partial
from typing import Callable

from .resources import _main, _ui_thread


@dataclass(frozen=True)
class _Slot:
    kind: str
    description: str
    register: Callable
    index: dict | None = None
    prefix: str = ""
    fixed: tuple = ()

    def fields(self):
        # 适配器的前两个参数统一为插件名和条目 ID，其余参数从现有注册入口推导。
        params = list(inspect.signature(self.register).parameters.values())[2:]
        return {p.name: p for p in params if p.name not in dict(self.fixed)}


def _command(reg, plugin, entry_id, description, handler, override_external=True):
    reg.register_ui_command(entry_id, description, handler, owner=plugin, override_external=override_external)


def _module(reg, plugin, entry_id, factory, priority=0):
    reg.register_ui_module(entry_id, factory, plugin_name=plugin, priority=priority)


def _output(
    reg,
    plugin,
    entry_id,
    name,
    description,
    *,
    groups=None,
    css="",
    summary=None,
    plan=None,
    view_factory=None,
    streaming_layout=None,
):
    reg.register_output_mode(
        entry_id,
        name,
        description,
        groups=groups,
        css=css,
        summary=summary,
        plan=plan,
        view_factory=view_factory,
        streaming_layout=streaming_layout,
        plugin_name=plugin,
    )


def _multiple(reg, slot, entry_id):
    """多实现的槽位按插件归属逐项回收。"""
    if slot in ("module", "message:output"):
        from ..contracts.message_layout import PREFIX

        key = PREFIX + entry_id if slot == "message:output" else entry_id
        return reg._ui_modules.get(key, []), key
    return {
        "identity:name": reg._identity_name_providers,
        "identity:avatar": reg._identity_avatar_providers,
        "message:factory": reg._message_factories,
    }.get(slot), None


def _current(reg, binding, plugin, slot, key):
    if binding.index is not None:
        return binding.index.get(key)
    items, module = _multiple(reg, slot, key)
    if items is None:
        return None
    if module:
        return next((v for v in items if v[0] == plugin), None)
    return next(
        (v for v in items if v.plugin_name == plugin and getattr(v, "provider_id", getattr(v, "name", None)) == key),
        None,
    )


def _catalog(reg, plugin):
    """显式绑定有专用索引的控件。其余区域完全由前端 declare_region 动态提供。"""
    from ..contracts.ui_slots import CONTENT, LIST_ITEM, PANEL, TOOLBAR_BUTTON

    slots = {
        "window": _Slot(PANEL, "独立窗口", reg.register_window, reg._windows),
        "card:floating": _Slot(PANEL, "浮动卡片", reg.register_floating_card, reg._floating_cards),
        "workbench:page": _Slot(PANEL, "工作台页面", reg.register_workbench_tab, reg._workbench_tabs),
        "titlebar:tab": _Slot(LIST_ITEM, "标题栏标签", reg.register_titlebar_tab, reg._titlebar_tabs),
        "titlebar:list": _Slot(PANEL, "标题栏标签和配套列表", reg.register_titlebar_list, reg._titlebar_tabs),
        "message:tag": _Slot(CONTENT, "消息标签渲染器", reg.register_tag_renderer, reg._tag_renderers),
        "message:fence": _Slot(CONTENT, "代码围栏渲染器", reg.register_fence_renderer, reg._fence_renderers),
        "message:factory": _Slot(CONTENT, "消息元素工厂", reg.register_message_factory),
        "identity:name": _Slot(CONTENT, "显示名", reg.register_identity_name_provider),
        "identity:avatar": _Slot(CONTENT, "头像", reg.register_identity_avatar_provider),
        "command": _Slot(LIST_ITEM, "界面命令", partial(_command, reg), reg._ui_commands),
        "module": _Slot(PANEL, "界面模块", partial(_module, reg)),
        "message:output": _Slot(CONTENT, "消息输出模式", partial(_output, reg)),
        "file:opener": _Slot(
            LIST_ITEM, "文件打开方式，需要 file.open", reg.register_file_opener, reg._file_openers, plugin + ":"
        ),
        "message:content": _Slot(CONTENT, "消息内容渲染器", reg.register_content_renderer, reg._content_renderers),
        "welcome:tab": _Slot(PANEL, "欢迎页标签", reg.register_welcome_tab, reg._welcome_tabs),
        "welcome:action": _Slot(CONTENT, "欢迎页点击动作", reg.register_welcome_action, reg._welcome_actions),
        "input:mention": _Slot(LIST_ITEM, "输入框提及候选", reg.register_mention_provider, reg._mention_providers),
        "message:inline": _Slot(PANEL, "消息内嵌面板", reg.register_card_inline_panel, reg._card_inline_panels),
        "footer:stat": _Slot(CONTENT, "消息页脚统计", reg.register_footer_stat, reg._footer_stats),
        "footer:action": _Slot(TOOLBAR_BUTTON, "消息页脚操作", reg.register_footer_action, reg._footer_actions),
        "workspace:page": _Slot(PANEL, "工作区页面", reg.register_workspace_page, reg._workspace_pages),
        "settings-tab": _Slot(PANEL, "独立设置页", reg.register_settings_tab, reg._settings_tabs, plugin + ":"),
        "titlebar:widget": _Slot(PANEL, "标题栏内嵌控件", reg.register_titlebar_widget, reg._titlebar_widgets),
    }
    for name, region in reg._regions.items():
        desc = region["kind"], region.get("description", "")
        group, _, target = name.partition(":")
        if name == "sidebar":
            binding = _Slot(*desc, reg.register_sidebar_item, reg._sidebar_items)
        elif name == "toolbar:input":
            binding = _Slot(*desc, reg.register_input_button, reg._input_buttons)
        elif group == "menu":
            binding = _Slot(
                *desc, reg.register_context_menu_action, reg._context_actions, target + ":", (("target", target),)
            )
        elif group == "settings":
            binding = _Slot(*desc, reg.register_settings_card, reg._settings_cards, fixed=(("section", target),))
        else:
            binding = _Slot(*desc, partial(_mount_region, reg, name))
        slots[name] = binding
    return slots


def _mount_region(reg, name, plugin, entry_id, *, payload, priority=0, metadata=None):
    if name in ("drawer:composer", "toolbar:composer_tray") and not callable(payload):
        raise TypeError("输入区槽位需要控件或控制器工厂")
    if name == "workbench:tab" and not (metadata or {}).get("tab_id"):
        raise ValueError("工作台徽标需要 metadata.tab_id")
    reg.register_slot_entry(name, entry_id, plugin, priority=priority, payload=payload, metadata=metadata)


def _describe(name, binding):
    fields = binding.fields()
    return dict(
        id=name,
        kind=binding.kind,
        description=binding.description,
        required=[k for k, p in fields.items() if p.default is p.empty],
        optional=[k for k, p in fields.items() if p.default is not p.empty],
    )


def _refresh(reg, plugin, slot):
    if slot == "footer:stat":
        reg.schedule_footer_refresh()
        return
    # 启动和热重载由加载器在整批注册提交后刷新。运行中的插件也可以独立增删入口。
    if not reg.is_loaded(plugin):
        return
    if slot in ("sidebar", "workspace:page", "card:floating", "window", "titlebar:list", "titlebar:tab"):
        reg.refresh_sidebar_launcher()
    elif slot == "toolbar:input":
        for window in tuple(reg._window_main_widgets.values()):
            try:
                window._build_plugin_input_buttons()
            except RuntimeError, AttributeError:
                continue
    elif slot == "welcome:tab":
        reg._schedule_welcome_refresh(plugin)
    elif slot == "titlebar:widget":
        reg._sync_titlebar_widgets()
    elif slot == "message:content":
        reg.refresh_custom_blocks(plugin)


def _remove_item(reg, plugin, slot, key, item):
    binding = _catalog(reg, plugin)[slot]
    if _current(reg, binding, plugin, slot, key) is not item:
        return False
    if binding.index is None:
        items, module = _multiple(reg, slot, key)
        items[:] = [v for v in items if v is not item]
        if module and not items:
            reg._ui_modules.pop(module, None)
        return True
    origin = {"window": "window", "card:floating": "card", "workbench:page": "page", "workspace:page": "workspace"}.get(
        slot
    )
    if origin:
        for dock_id, dock in tuple(reg._floating_cards.items()):
            if dock.plugin_name == plugin and getattr(dock, "source_id", None) == key and dock.origin == origin:
                reg._discard_docked_page(dock_id)
    if slot == "card:floating":
        popout = "popout:" + key
        if getattr(reg._windows.get(popout), "plugin_name", None) == plugin:
            reg.close_window(popout)
            del reg._windows[popout]
        if key in reg._workbench_card_tabs:
            reg._close_workbench_card_tab(key)
        reg._remove_cards(plugin, [key], restore=False)
        return True
    if slot == "window":
        reg.close_window(key)
        reg._window_command_names.pop(key, None)
    if slot == "workbench:page":
        reg._workbench_tab_command_names.pop(key, None)
    if slot in ("titlebar:list", "titlebar:tab"):
        reg._titlebar_lists.pop(key, None)
    if slot == "message:content":
        reg._custom_refresh.retire([key])
    if slot == "message:inline":
        reg.detach_card_inline_panel(key)
    if slot == "command":
        reg.unregister_ui_command(key)
        return True
    del binding.index[key]
    if slot == "workbench:page":
        reg._notify_workbench_tabs()
    return True


def _primary(reg, slot, options, entry_id):
    if slot != "card:floating":
        return ""
    primary = (options.get("metadata") or {}).get("primary_entry")
    kind = primary.get("kind") if isinstance(primary, dict) else primary
    target = {"sidebar": "sidebar", "titlebar": "titlebar:tab"}.get(kind)
    if target:
        binding = _catalog(reg, "")[target]
        if entry_id in binding.index or reg.get_region_entry(target, entry_id):
            raise ValueError(f"派生入口已被占用 {entry_id}")
    return target


def _attach(reg, scope, slot, entry_id, binding, options):
    key = binding.prefix + entry_id
    lease = (scope.plugin, slot, entry_id)
    existing = _current(reg, binding, scope.plugin, slot, key)
    original = reg.get_region_entry(slot, entry_id)
    # E1 自动卡只允许归属插件用更高优先级的自绘设置替代，撤销后恢复。
    automatic = (
        slot == "settings:plugins"
        and original is not None
        and original.plugin_name == scope.plugin
        and original.payload is existing
        and original.metadata.get("auto_config_card")
        and isinstance(options.get("priority"), int)
        and options["priority"] > original.priority
    )
    if lease in reg._slot_handles or ((original is not None or existing is not None) and not automatic):
        raise ValueError(f"槽位条目已被占用 {slot}/{entry_id}")
    fields = binding.fields()
    if unknown := options.keys() - fields.keys():
        raise TypeError(f"不支持的槽位参数 {sorted(unknown)}")
    if "metadata" in options:
        metadata = dict(options["metadata"] or {})
        if "auto_config_card" in metadata:
            raise ValueError("自动配置卡标记由宿主维护")
        options["metadata"] = metadata
    if "priority" in options and not isinstance(options["priority"], int):
        raise TypeError("priority 必须为整数")
    for field in (
        "on_click",
        "on_right_click",
        "action_func",
        "enabled_func",
        "render_func",
        "widget_class",
        "provider",
        "handler",
        "widget_factory",
        "list_func",
        "on_selected",
        "can_open",
        "open_file",
        "history_loader",
        "condition_func",
        "factory_func",
        "resolve_func",
        "factory",
        "context_provider",
        "list_factory",
    ):
        if (
            field in options
            and not callable(options[field])
            and not (options[field] is None and fields[field].default is None)
        ):
            raise TypeError(f"{field} 必须可调用")

    primary = _primary(reg, slot, options, entry_id)
    if slot == "window" and entry_id.startswith("popout:"):
        raise ValueError("popout: 为卡片弹窗保留")
    commands_before = set(reg._ui_commands)
    commands = {}
    derived = None
    token = object()
    entry = item = None

    def detach():
        current = reg._slot_handles.get(lease)
        if current is None or current[0] is not token:
            return
        del reg._slot_handles[lease]
        # 旧代延迟释放时，注册表可能已重新装配。只移除本次注册产生的对象。
        changed = False
        if entry is not None and reg.get_region_entry(slot, entry_id) is entry:
            changed = True
            del reg._regions[slot]["entries"][entry_id]
            reg._notify_region_changes({slot})
        if item is not None and _remove_item(reg, scope.plugin, slot, key, item):
            changed = True
        if automatic and key not in reg._settings_cards and reg.get_region_entry(slot, entry_id) is None:
            reg._settings_cards[key] = original.payload
            reg._regions[slot]["entries"][entry_id] = original
        if derived is not None and _remove_item(reg, scope.plugin, primary, entry_id, derived):
            child = reg.get_region_entry(primary, entry_id)
            if child is not None and child.payload is derived:
                del reg._regions[primary]["entries"][entry_id]
        for name, spec in commands.items():
            if reg._ui_commands.get(name) is spec:
                reg.unregister_ui_command(name)
        if changed:
            _refresh(reg, scope.plugin, slot)

    # 注册按钮时附带的命令或控件通知可能失败，部分写入也要撤回。
    reg._slot_handles[lease] = (token, scope, detach)
    try:
        try:
            if binding.register(scope.plugin, entry_id, **dict(binding.fixed), **options) is False:
                raise PermissionError(f"前端拒绝挂载 {slot}/{entry_id}")
        finally:
            entry = reg.get_region_entry(slot, entry_id)
            item = _current(reg, binding, scope.plugin, slot, key)
            if primary:
                derived = _catalog(reg, scope.plugin)[primary].index.get(entry_id)
            for name in reg._ui_commands.keys() - commands_before:
                spec = reg._ui_commands[name]
                if spec[2] == scope.plugin and name in (entry_id, f"{scope.plugin}:{entry_id}"):
                    commands[name] = spec
        if lease not in reg._slot_handles:
            raise RuntimeError("注册期间插件已卸载")
        release = scope.on_dispose(lambda: _main(detach))
    except BaseException:
        detach()
        raise
    reg._slot_handles[lease] = (token, scope, release)
    _refresh(reg, scope.plugin, slot)
    return True


def mount_proxy(reg, plugin, slot, entry_id, **options):
    """隔离进程只能提供内容。已核验的宿主代理走同一挂载和回收流程，能力不传入子进程。"""
    from drifox_zero.capabilities.registry import CapabilityRegistry

    _ui_thread()
    if plugin not in reg._isolated_ui or slot not in {"window", "card:floating", "welcome:tab"}:
        raise PermissionError("无效的隔离视图")
    scope = CapabilityRegistry.get_instance().scope_for(plugin, "ui")
    return _attach(reg, scope, slot, entry_id, _catalog(reg, plugin)[slot], options)


def slots(host, ctx):
    def invoke(action, *, slot="", entry_id="", **options):
        from ..ui_plugin_registry import UIPluginRegistry
        from .ui_entry import _SlotHost

        _ui_thread()
        injected = isinstance(host, _SlotHost) and host.plugin == ctx.plugin
        reg = host.registry if injected else UIPluginRegistry.get_instance()
        views = host.views if injected else None
        # 原地升级保留的旧注册表实例没有经历新一代初始化。
        reg.__dict__.setdefault("_slot_handles", {})
        if slot in ("message:tag", "message:fence") and isinstance(entry_id, str):
            entry_id = entry_id.strip().lower()
        if views is not None and getattr(reg, "_native_views", {}).get(ctx.plugin) is not views:
            raise PermissionError("视图已卸载")
        if not views and (ctx.plugin in getattr(reg, "_native_views", {}) or ctx.plugin in reg._isolated_ui):
            if action == "list":
                return []
            raise PermissionError("隔离视图需要使用对应的视图桥")
        catalog = _catalog(reg, ctx.plugin)
        if views:
            catalog = {k: catalog[k] for k in ("window", "card:floating")}
        if action == "list":
            return [_describe(name, binding) for name, binding in catalog.items()]
        if not ctx.plugin or ctx.scope is None:
            raise PermissionError("挂载需要插件作用域")
        if slot not in catalog or not isinstance(entry_id, str) or not entry_id.strip():
            raise ValueError("需要前端已声明的槽位和非空条目 ID")
        if action == "register":
            if views is not None:
                options["widget_class"] = views._bind(ctx.plugin, entry_id, options["widget_class"])
                if slot == "card:floating":
                    options["metadata"] = {**(options.get("metadata") or {}), "primary_entry": "sidebar"}
            return _attach(reg, ctx.scope, slot, entry_id, catalog[slot], options)
        if action == "update":
            current = reg._slot_handles.get((ctx.plugin, slot, entry_id))
            card = reg._floating_cards.get(entry_id)
            if (
                slot != "card:floating"
                or not current
                or current[1] is not ctx.scope
                or not card
                or card.plugin_name != ctx.plugin
            ):
                return False
            if set(options) != {"metadata"}:
                raise ValueError("卡片更新只支持 metadata")
            metadata = dict(options["metadata"])
            if metadata.get("primary_entry") != card.metadata.get("primary_entry") or "auto_config_card" in metadata:
                raise ValueError("不能通过元数据更改派生入口")
            if metadata == card.metadata:
                return True
            changed = metadata.keys() ^ card.metadata.keys()
            changed.update(key for key in metadata.keys() & card.metadata.keys() if metadata[key] != card.metadata[key])
            card.metadata.clear()
            card.metadata.update(metadata)
            if changed == {"sidebar_badge"} and reg.is_loaded(ctx.plugin):
                # 数字角标不改变工作区或团队归属，避免全量重挂页签及跨进程查询。
                reg.refresh_sidebar_launcher(badge_card_id=entry_id)
            else:
                _refresh(reg, ctx.plugin, slot)
            return True
        if action == "unregister":
            current = reg._slot_handles.get((ctx.plugin, slot, entry_id))
            if current is None or current[1] is not ctx.scope:
                return False
            current[2]()
            return True
        raise ValueError(f"不支持的槽位操作 {action!r}")

    return invoke
