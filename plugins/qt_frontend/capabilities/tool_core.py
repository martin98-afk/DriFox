"""Qt 桌面前端在工具上下文中的能力。"""

from __future__ import annotations

from typing import Any


def _artifacts_show(host: Any):
    """tool surface 的成果推送：host 是 ToolResources，无窗口引用。

    经 UIPluginRegistry 解析活跃 MainWidget 后复用 ui_core 同名实现；
    取不到窗口返回恒 0 的空实现（后台工具无窗口是正常状态，非错误）。
    工具插件的常规通道是 ``ToolResult.artifacts`` 字段（自动挂成果栏），
    本能力用于异步任务完成后显式回填原卡（target="call"）。
    """
    real = None
    try:
        from ..dependencies import extensions_capabilities

        real = extensions_capabilities.active_main_widget()
    except Exception:  # noqa: BLE001 - 无窗口场景返回空实现
        real = None
    if real is None:
        return lambda items, target="latest", call_id="": 0
    from .ui_core import _ui_artifacts_show

    return _ui_artifacts_show(real)


def _inspect(host):
    """仅供显式授权的调试工具查询已注册项目与控件。"""
    from ..ui_plugin_registry import UIPluginRegistry

    registry = UIPluginRegistry.get_instance()
    queries = {
        "get_floating_card_widget": registry.get_floating_card_widget,
        "get_floating_cards": registry.get_floating_cards,
        "get_sidebar_items": registry.get_sidebar_items,
        "get_input_buttons": registry.get_input_buttons,
        "get_workbench_tabs": registry.get_workbench_tabs,
        "get_window_infos": registry.get_window_infos,
        "get_ui_command_names": registry.get_ui_command_names,
    }

    def inspect_ui(query, *args):
        return queries[query](*args)

    return inspect_ui


def _desktop_inspect(host, ctx):
    if ctx.plugin == "system-diagnostics":
        from .assistant_desktop import bind

        return bind(host, ctx, write=False)


def _desktop_configure(host, ctx):
    if ctx.plugin == "capability-manager":
        from .assistant_desktop import bind

        return bind(host, ctx, write=True)


def _preview(host):
    from ..live_preview import for_executor

    return for_executor(host)


def _rebuild(host):
    from ..live_preview import rebuild_for_executor

    return rebuild_for_executor(host)


def _studio_edit(host, ctx):
    from ..live_preview import studio_for_executor

    return studio_for_executor(host, ctx)


def _card_show(host, ctx):
    """工具只允许展开自己的卡片并投递数据。所有窗口解析与控件操作均在主线程。"""
    from .ui_bridge import _dispatch
    from .ui_core import _can_deliver, _ui_card_show

    def show(card_id, *, reveal=True, payload=None):
        if not reveal or not isinstance(card_id, str) or (payload is not None and not isinstance(payload, dict)):
            return False
        data = dict(payload) if payload is not None else None

        def open_card():
            from ..dependencies import extensions_capabilities
            from ..ui_plugin_registry import UIPluginRegistry

            if not _can_deliver(ctx):
                return False
            window_id = getattr(host, "_window_id", "") or getattr(getattr(host, "_backend", None), "_window_id", "")
            if window_id:
                window = UIPluginRegistry.get_instance()._window_main_widgets.get(window_id)
                if window is None:
                    return False
            else:
                window = extensions_capabilities.active_main_widget()
            return _ui_card_show(window, ctx)(card_id, reveal=True, payload=data)

        # 工作线程可能仍持有会话锁，不能等主线程操作控件。主线程直调保留实际结果。
        result = _dispatch(open_card, wait=False)
        return {"submitted": True} if result is None else result

    return show


def register(registry) -> None:
    registry.register("ui.card.show", _card_show, surface="tool", owner="qt_frontend")
    registry.register("service.qt_frontend:desktop_inspect", _desktop_inspect, surface="tool", owner="qt_frontend")
    registry.register("service.qt_frontend:desktop_configure", _desktop_configure, surface="tool", owner="qt_frontend")
    registry.register("service.qt_frontend:live_rebuild", _rebuild, surface="tool", owner="qt_frontend")
    registry.register("service.qt_frontend:live_preview", _preview, surface="tool", owner="qt_frontend")
    registry.register("service.qt_frontend:studio_edit", _studio_edit, surface="tool", owner="qt_frontend")
    registry.register("service.qt_frontend:inspect", _inspect, surface="tool", owner="qt_frontend")
    registry.register("ui.artifacts.show", _artifacts_show, surface="tool", owner="qt_frontend")
