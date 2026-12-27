"""桌面前端的启动、装配与能力发布。重型 Qt 模块在入口真正调用时才导入。"""


def _launch():
    from ..utils.thread_guard import install_guard, start_watchdog

    install_guard()
    start_watchdog()
    from ..desktop import main

    return main()


def _preview(root, name):
    """离屏预览仅在独立宿主中加载草稿，调用方不持有可写的全局注册表。"""
    from contextlib import contextmanager

    @contextmanager
    def load():
        from ..dispatch import install_dispatcher

        install_dispatcher()
        from drifox_zero.capabilities import catalog

        from ..dependencies import extensions_manager

        manager = extensions_manager()
        info = manager._scan_one_plugin_dir(root, "user", activate=False)
        if not info or info.load_blocked or not info.has_component("ui"):
            raise ValueError("宿主拒绝加载，请检查清单、API 版本和 UI 目录")
        if info.manifest_warnings:
            raise ValueError(f"清单有问题 {info.manifest_warnings}")
        unknown = catalog.unknown_declared(info.manifest.get("capabilities", []))
        if unknown:
            raise ValueError(f"未识别的能力 {unknown}")
        if manager.get_plugin(name) is not None:
            raise ValueError(f"预览需要独立的加载环境 {name}")
        manager._plugins[name] = info
        registry = _registry()
        try:
            if not registry.load_plugin(name, root):
                raise ValueError("真实 UI 注册失败，请查看 register_ui 和导入错误")
            entries = [(k, v.container, v) for k, v in registry.get_floating_cards().items() if v.plugin_name == name]
            entries += [(w.window_id, "window", w) for w in registry.get_window_infos() if w.plugin_name == name]
            yield entries
        finally:
            try:
                registry.unload_plugin(name)
            finally:
                manager._plugins.pop(name, None)

    return load()


def _modules():
    from ..widgets.modules.bottom_toolbar_module import BottomToolbarModule
    from ..widgets.modules.chat_area_module import ChatAreaModule
    from ..widgets.modules.input_card_module import InputCardModule
    from ..widgets.modules.system_cards_module import SystemCardsModule
    from ..widgets.modules.title_bar_module import TitleBarModule

    return TitleBarModule, ChatAreaModule, SystemCardsModule, InputCardModule, BottomToolbarModule


def _registry():
    from ..ui_plugin_registry import UIPluginRegistry

    return UIPluginRegistry.get_instance()


def _bind_owner(scope, owner):
    from ..capabilities.resources import bind_owner

    return bind_owner(scope, owner)


def _connect(pool, signal, callback, *, latest=False):
    from ..capabilities.resources import connect

    return connect(pool, signal, callback, latest)


def _timer(pool, interval_ms, callback):
    from ..capabilities.resources import timer

    return timer(pool, interval_ms, callback)


def _refresh_views(changes, undo):
    from ..live_ui import refresh

    refresh(changes, undo)


def register_system(services):
    if services.surface == "runtime":
        services.provide("bind_owner", _bind_owner)
        services.provide("connect", _connect)
        services.provide("timer", _timer)
        from .api import register as register_api

        register_api(services)
        from .. import frontend

        services.provide("active_view", frontend.active_view)
        services.provide("identity", frontend.identity)
        services.provide("hook_draft", frontend.hook_draft)
        services.provide("confirm_process", frontend.confirm_process)
        services.provide("subagent", frontend.subagent)
        services.provide("launch", _launch)
        services.provide("preview", _preview)
        services.provide("refresh_views", _refresh_views)
        services.provide("modules", _modules)
        services.provide("registry", _registry)
        return

    if services.surface == "ui":
        from ..capabilities.ui_core import register
        from ..capabilities import conversation, history_core

        conversation.register(services)
        history_core.register(services)
    elif services.surface == "tool":
        from ..capabilities.tool_core import register
    else:
        return

    register(services)
