"""可选前端契约的桌面实现。只在已安装事件循环后导入具体控件。"""

from loguru import logger

from .dependencies import dispatch


def available():
    return dispatch.frontend_attached()


def _registry():
    from .ui_plugin_registry import UIPluginRegistry

    return UIPluginRegistry.get_instance()


def view_controls():
    from .capabilities.ui_entry import UIEntry

    return UIEntry(_registry())


def load(plugin, path):
    return available() and _registry().ensure_plugin_loaded(plugin, path)


def reload(plugin, path):
    return available() and _registry().reload_plugin(plugin, path)


def loaded(plugin):
    return available() and _registry().is_loaded(plugin)


def unload(plugin):
    if available():
        return _registry().unload_plugin(plugin)


def release(plugin):
    if not available():
        return 0
    from .window_services import get_window_services

    return len(get_window_services().unregister_plugin(plugin))


def refresh_launcher():
    if available():
        _registry().refresh_sidebar_launcher()


def settings_registered(plugin):
    if not available():
        return False
    card = _registry().get_region_entry("settings:plugins", f"{plugin}-config")
    return bool(card and card.plugin_name == plugin and card.metadata.get("auto_config_card"))


def register_settings(plugin, title):
    from .widgets.cards.settings.plugin_config_card import make_card_class

    _registry().register_settings_card(
        plugin, f"{plugin}-config", title, make_card_class(plugin), metadata={"auto_config_card": True}
    )


def remove_settings(plugin):
    if available():
        _registry().unregister_auto_config_cards(plugin)


def active_view():
    if not available():
        return None

    def valid(view):
        return view is not None and dispatch.alive(view) and not getattr(view, "_is_destroyed", False)

    try:
        from .widgets.tab_manager_window import TabManagerWindow

        tabs = TabManagerWindow.get_instance()
        win = tabs.get_current_window() if tabs is not None else None
        if valid(win):
            return win
    except Exception:
        pass
    registry = _registry()
    cached = getattr(registry, "_main_widget", None)
    if valid(cached):
        return cached
    windows = getattr(registry, "_window_main_widgets", None) or {}
    return next((win for win in windows.values() if valid(win)), None)


def identity(kind, ctx):
    if not available():
        return ""
    registry = _registry()
    providers = registry.get_identity_name_providers() if kind == "name" else registry.get_identity_avatar_providers()
    for info in providers:
        try:
            value = info.resolve_func(ctx)
        except Exception:
            continue
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def refresh_fonts(scope):
    if not available():
        return
    from .window_registry import alive_window_instances

    for window in alive_window_instances():
        try:
            if not getattr(window, "_is_destroyed", False):
                window._apply_runtime_ui_settings(scope=scope)
        except Exception as exc:
            logger.warning(f"更新字体失败 {exc}")


def themes():
    if not available():
        return ()
    from .utils.theme_manager import theme_manager

    return tuple(theme_manager.list_themes())


def reload_themes():
    if available():
        from .utils.theme_manager import theme_manager

        theme_manager.reload()


def clear_render_caches():
    if available():
        from .utils.memory_governor import _cleanup_global_lru_caches

        _cleanup_global_lru_caches(include_tokens=False)


def refresh_theme():
    if available():
        from .utils.theme_manager import theme_manager

        theme_manager.dispatch_refresh()


def light_mode():
    if not available():
        return False
    from .utils.theme_manager import theme_manager

    return theme_manager.is_light_theme()


def sync_directory(plugin, provider):
    if available():
        return _registry().register_sync_directory(plugin, provider)
    raise RuntimeError("未启用同步目录扩展")


def sync_directories():
    if not available():
        return ()
    from .ui_plugin_registry import UIPluginRegistry

    return UIPluginRegistry.registered_sync_directories()


def sync_files():
    if not available():
        return {}
    from .ui_plugin_registry import UIPluginRegistry

    return UIPluginRegistry.registered_sync_files()


def hook_draft(hook_id, draft):
    if not available():
        return False
    registry = _registry()
    registry.reveal_floating_card("capability-manager")
    page = registry.get_floating_card_widget("capability-manager")
    if page is None:
        return False
    page.open_hook_draft(hook_id, draft)
    return True


def subagent(scope_id):
    if not available():
        return None
    from .window_services import get_window_services

    return get_window_services().get("subagent", scope_id)


def mcp_launch_consent(name, argv, source, done):
    """向用户显示实际启动参数，只返回用户决定的异步回执与撤销操作。"""
    if not available():
        return None
    from .widgets.mcp_confirm_bar import begin_mcp_launch

    return begin_mcp_launch(name, argv, source, done)


def confirm_process(plugin, argv, cwd, timeout):
    if not available():
        return False
    try:
        from PyQt5.QtWidgets import QApplication

        from .capabilities import ui_bridge
        from .widgets import common_dialogs

        # ★ 预热兜底（幂等）：启动期 ui_core 注册已在主线程预热 _Dispatcher；
        # 若单例仍未建（异常路径），此处以调用线程兜底建——至少保证单例存在。
        ui_bridge.preheat_main_thread_dispatcher()

        def _ask() -> bool:
            box = {"ok": False}
            cwd_line = f"\n工作目录：{cwd}" if cwd else ""
            dlg = common_dialogs.ConfirmDialog(
                title="插件请求启动后台进程",
                content=(
                    f"插件「{plugin}」请求启动后台进程：\n"
                    f"{argv[0]}（共 {len(argv)} 个参数）{cwd_line}\n\n"
                    "该进程随主程序退出而终止；拒绝后本会话内该插件不能再启动进程。"
                ),
                confirm_text="允许",
                cancel_text="拒绝",
                parent=QApplication.activeWindow(),
            )
            dlg.confirmed.connect(lambda: box.__setitem__("ok", True))
            dlg.exec()
            return bool(box["ok"])

        return bool(ui_bridge._dispatch(_ask, timeout=timeout))
    except Exception as e:
        logger.warning(f"[process.start] 首启确认弹窗失败（{e}），按拒绝处理")
        return False
