"""桌面前端的启动、装配与能力发布。重型 Qt 模块在入口真正调用时才导入。"""


def _run_desktop(*, runtime, instance="Drifox"):
    from ..utils.thread_guard import install_guard, start_watchdog

    install_guard()
    start_watchdog()
    from ..desktop import main

    from ..dependencies import backend_desktop
    from ..frontend import handle_remote

    release = backend_desktop(handle_remote)
    try:
        return main(runtime=runtime, instance=instance)
    finally:
        release()


def _launch():
    from ..dependencies import desktop_runtime

    return _run_desktop(runtime=desktop_runtime)


def _preview(root, name):
    """离屏预览仅在独立宿主中加载草稿，调用方不持有可写的全局注册表。"""
    from contextlib import contextmanager

    @contextmanager
    def load():
        from ..dispatch import install_dispatcher

        install_dispatcher()
        from ..dependencies import ui_startup

        with ui_startup.preview(root, name):
            registry = _registry()
            try:
                if not registry.load_plugin(name, root):
                    raise ValueError("真实 UI 注册失败，请查看 register_ui 和导入错误")
                entries = [(k, v.container, v) for k, v in registry.get_floating_cards().items() if v.plugin_name == name]
                entries += [(w.window_id, "window", w) for w in registry.get_window_infos() if w.plugin_name == name]
                yield entries
            finally:
                registry.unload_plugin(name)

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


def _video_poster(path, *, max_side=384):
    """调用方在后台取本地视频封面，不启动播放器。"""
    from ..utils.video_poster import video_poster

    return video_poster(path, max_side=max_side)


def _refresh_views(changes, undo):
    from ..live_ui import refresh

    refresh(changes, undo)


def _register_entries(pool):
    register = pool["interaction.entry.register"]
    register("desktop", _launch)
    register("ui-preview", _preview)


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
        services.provide("register_entries", _register_entries)
        services.provide("run_desktop", _run_desktop)
        services.provide("video_poster", _video_poster)
        services.provide("refresh_views", _refresh_views)
        services.provide("modules", _modules)
        services.provide("registry", frontend.view_controls)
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
