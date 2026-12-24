# -*- coding: utf-8 -*-
"""/todos 命令的执行体（system-core 插件）

命令元数据在 ``commands/todos.md``（frontmatter ``type: function``），本模块
提供对应的 Python handler：

- 当前会话有待办 → 挂到该会话最新 assistant 卡片的内嵌任务列表面板
- 当前会话无待办 → 通知「暂无待办事项」

主程序不再持有 /todos 业务分支（handler 走全局 ``FunctionCommandHandlers``）。
"""

from loguru import logger

from .todo_bridge import read_todos

COMMAND_NAME = "todos"
_PLUGIN_NAME = "system-core"

_bridge = None


def register_commands(bridge) -> None:
    global _bridge
    _bridge = bridge
    from app.core.commands.builtin_commands import FunctionCommandHandlers

    FunctionCommandHandlers.register(COMMAND_NAME, handle_command)


def unregister_commands() -> None:
    global _bridge
    _bridge = None
    from app.core.commands.builtin_commands import FunctionCommandHandlers

    FunctionCommandHandlers.unregister(COMMAND_NAME)


def _notify(mw, title: str) -> None:
    """无待办提示（优先走 ui.notify 能力，失败退回日志）"""
    try:
        from app.plugins.capabilities.resolve import pool_for

        pool = pool_for(_PLUGIN_NAME, surface="ui", host=mw)
        if pool is not None and "ui.notify" in pool:
            pool["ui.notify"](title, "", "info", 1000)
            return
    except Exception as e:  # noqa: BLE001 - 通知失败不影响命令返回
        logger.debug(f"[system-core] 通知失败: {e}")
    logger.info(f"[system-core] {title}")


def handle_command(args: str = "") -> None:
    """``/todos`` handler（签名对齐 FunctionCommandHandlers）"""
    try:
        from app.plugins.capabilities.resolve import active_main_widget

        mw = active_main_widget()
    except Exception as e:  # noqa: BLE001 - 命令链异常不打断输入
        logger.warning(f"[system-core] /{COMMAND_NAME} 上下文解析失败: {e}")
        return
    if mw is None:
        return
    sid = str(getattr(mw, "_current_session_id", "") or "")
    todos = read_todos(mw, sid)
    if not todos:
        _notify(mw, "暂无待办事项")
        return
    if _bridge is None or not _bridge.show_for(mw, sid, todos):
        _notify(mw, "当前没有可用的消息卡片")
