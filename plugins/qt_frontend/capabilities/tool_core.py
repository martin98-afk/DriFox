"""Qt 桌面前端在工具上下文中的能力。"""

from __future__ import annotations

from typing import Any


def _artifacts_show(host: Any):
    """tool surface 的成果推送：host 是 ToolExecutor，无窗口引用。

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


def _preview(host):
    from ..live_preview import for_executor

    return for_executor(host)


def _rebuild(host):
    from ..live_preview import rebuild_for_executor

    return rebuild_for_executor(host)


def register(registry) -> None:
    registry.register("service.qt_frontend:live_rebuild", _rebuild, surface="tool", owner="qt_frontend")
    registry.register("service.qt_frontend:live_preview", _preview, surface="tool", owner="qt_frontend")
    registry.register("service.qt_frontend:inspect", _inspect, surface="tool", owner="qt_frontend")
    registry.register("ui.artifacts.show", _artifacts_show, surface="tool", owner="qt_frontend")
