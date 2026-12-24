# -*- coding: utf-8 -*-
"""system-core 插件 UI 组件入口

1. **任务列表卡片面板**：``register_card_inline_panel(panel_id="todo")`` 注册
   ``InlineTodoPanel``（从主程序内建任务看板迁入）。
2. **会话投影桥**（``TodoBridge``）：订阅卡片工具结果 / 历史恢复 / 切会话事件，
   把「当前会话」的待办挂到该会话最新 assistant 卡片上；迁卡只在同会话内进行。
   待办状态由 ``tools/task_tools.py`` 写入窗口级 KV（键 ``todo:<session_id>``），
   本组件只读该容器做投影（待办不落盘，跨重启不恢复）。
3. **/todos 命令**：命令元数据在 ``commands/todos.md``，handler 在
   ``command_handler.py``。

模块级 ``_bridge`` 必须活到插件卸载：它持有订阅回调与迁卡桶。
"""

from loguru import logger

from .todo_bridge import PANEL_ID, TodoBridge
from .todo_panel import InlineTodoPanel

_PLUGIN_NAME = "system-core"

_bridge = None


def register_ui(registry) -> None:
    """注册任务列表面板 + 事件投影 + /todos 命令"""
    global _bridge
    try:
        registry.register_card_inline_panel(
            plugin_name=_PLUGIN_NAME,
            panel_id=PANEL_ID,
            widget_class=InlineTodoPanel,
            order=10,
            metadata={"title": "任务列表", "icon": "todo"},
        )
    except Exception as e:  # noqa: BLE001 - 注册失败不拖垮宿主
        logger.warning(f"[system-core] 任务列表面板注册失败: {e}")
        return
    _bridge = TodoBridge()
    for event, handler in (
        ("assistant_card.tool_result", _bridge.on_tool_result),
        ("assistant_card.restored", _bridge.on_restored),
        ("session_bound", _bridge.on_session_bound),
    ):
        try:
            registry.subscribe_event(_PLUGIN_NAME, event, handler)
        except Exception as e:  # noqa: BLE001 - 单事件订阅失败不拦其余
            logger.warning(f"[system-core] 任务列表订阅 {event} 失败: {e}")
    try:
        from .command_handler import register_commands

        register_commands(_bridge)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[system-core] /todos 命令注册失败: {e}")


def unload_ui(registry) -> None:
    """停桥接、注销 /todos 命令（面板实例由 UIPluginRegistry 摘除）"""
    global _bridge
    try:
        from .command_handler import unregister_commands

        unregister_commands()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[system-core] /todos 命令注销失败: {e}")
    if _bridge is not None:
        try:
            _bridge.stop()
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[system-core] 任务列表桥接停止失败: {e}")
        _bridge = None
