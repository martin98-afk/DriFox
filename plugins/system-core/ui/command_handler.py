# -*- coding: utf-8 -*-
"""/todos 和 /selftest 命令的执行体（system-core 插件）

命令元数据在 ``commands/todos.md``（frontmatter ``type: function``），本模块
提供对应的 Python handler：

- 当前会话有待办 → 挂到该会话最新 assistant 卡片的内嵌任务列表面板
- 当前会话无待办 → 通知「暂无待办事项」

主程序不再持有 /todos 业务分支。跨层依赖只走 ``drifox_zero.sdk``：命令处理器
表 ``FunctionCommandHandlers``、能力池 ``pool_for`` 与窗口枚举
``TabManagerWindow`` / ``alive_window_instances``。
"""

import os
import sys
from pathlib import Path

from loguru import logger
from PyQt5.QtCore import QTimer, QUrl
from PyQt5.QtGui import QDesktopServices

from drifox_zero.sdk import FunctionCommandHandlers, TabManagerWindow, alive_window_instances, pool_for

from .todo_bridge import read_todos

COMMAND_NAME = "todos"
_PLUGIN_NAME = "system-core"

_bridge = None
_watch = None


def _active_window():
    """当前活跃对话窗口（TabManager 当前选中 → 任一存活窗口）"""
    try:
        tm = TabManagerWindow.get_instance()
        win = tm.get_current_window() if tm is not None else None
        if win is not None:
            return win
    except Exception:  # noqa: BLE001
        pass
    try:
        wins = list(alive_window_instances() or [])
        return wins[0] if wins else None
    except Exception:  # noqa: BLE001
        return None


def register_commands(bridge, registry) -> None:
    global _bridge
    _bridge = bridge
    FunctionCommandHandlers.register(COMMAND_NAME, handle_command)
    if not getattr(sys, "frozen", False) and not os.environ.get("DRIFOX_SELFTEST_OUTPUT"):
        # 命令面板和输入框共用同一条注册记录。插件卸载时由宿主按 owner 清理。
        registry["ui.slots"](
            "register",
            slot="command",
            entry_id="selftest",
            description="后台自测 · status 查看进度 · stop 停止 · report 打开报告",
            handler=handle_selftest,
            override_external=False,
        )


def unregister_commands() -> None:
    global _bridge
    _bridge = None
    FunctionCommandHandlers.unregister(COMMAND_NAME)
    _stop_watch()


def _notify(mw, title: str, message="", kind="info", duration=1000) -> None:
    """优先走 ui.notify 能力，失败退回日志。"""
    try:
        pool = pool_for(_PLUGIN_NAME, surface="ui", host=mw)
        if pool is not None and "ui.notify" in pool:
            pool["ui.notify"](title, message, kind, duration)
            return
    except Exception as e:  # noqa: BLE001 - 通知失败不影响命令返回
        logger.debug(f"[system-core] 通知失败: {e}")
    logger.info(f"[system-core] {title} {message}")


def handle_command(args: str = "") -> None:
    """``/todos`` handler（签名对齐 FunctionCommandHandlers）"""
    mw = _active_window()
    if mw is None:
        return
    sid = str(getattr(mw, "_current_session_id", "") or "")
    todos = read_todos(mw, sid)
    if not todos:
        _notify(mw, "暂无待办事项")
        return
    if _bridge is None or not _bridge.show_for(mw, sid, todos):
        _notify(mw, "当前没有可用的消息卡片")


def _stop_watch():
    global _watch
    if _watch is not None:
        _watch.stop()
        _watch.deleteLater()
        _watch = None


def _show_result(mw, result):
    kind = {"passed": "success", "failed": "error", "timeout": "error"}.get(result["status"], "info")
    hint = "/selftest report 打开报告" if result.get("report") else result.get("error", "")
    if result["status"] == "running" and not result.get("stopping"):
        hint = "/selftest status 查看进度 · /selftest stop 停止"
    title = result["summary"]
    if result.get("busy"):
        title = "已有任务在运行 · " + title
    _notify(mw, title, hint, kind, 3000 if result["status"] == "running" else 5500)


def handle_selftest(args: str = "") -> None:
    """在独立进程里跑固定的离屏场景。只有用户要求看报告时才打开浏览器。"""
    global _watch
    mw = _active_window()
    if getattr(sys, "frozen", False) or os.environ.get("DRIFOX_SELFTEST_OUTPUT"):
        _notify(mw, "后台自测需要在源码版主进程中运行", duration=4000)
        return
    try:
        from tools.ui_selftest import request

        arg = args.strip().lower()
        if arg == "report":
            result = request("status")
            path = result.get("report")
            if not path:
                _show_result(mw, result)
            elif not Path(path).is_file() or not QDesktopServices.openUrl(QUrl.fromLocalFile(path)):
                _notify(mw, "无法打开自测报告", path, "error", 5000)
            return
        if arg in ("status", "stop"):
            result = request(arg)
            if result["status"] != "running":
                _stop_watch()
            _show_result(mw, result)
            return
        result = request("start", arg or "all")
    except (ImportError, ValueError, OSError, RuntimeError) as exc:
        _notify(mw, "无法启动后台自测", str(exc), "error", 5000)
        return
    _show_result(mw, result)
    if result["status"] != "running" or _watch is not None:
        return

    def check():
        result = request("status")
        if result["status"] != "running":
            _stop_watch()
            _show_result(_active_window(), result)

    _watch = QTimer()
    _watch.timeout.connect(check)
    _watch.start(500)
