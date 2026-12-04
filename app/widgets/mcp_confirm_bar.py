# -*- coding: utf-8 -*-
"""MCP 非内置源启动确认条（全局入口，不依赖 MCP 设置卡）。

need_confirm 原先只在 MCP 设置卡的连接回调里接线：插件工具直连
MCPClientManager（desktop-automation 的 enable_ephemeral）撞到门禁时没有任何
UI 路径，用户不打开设置卡就永远看不到确认入口，自动开启等于死路。

这里把确认条抽成与设置卡无关的全局入口：

- install()：主窗口在主线程调用一次，建立信号桥；此后任意线程调用
  request_mcp_confirm() 都经 Qt 队列投递回主线程弹条。
- 允许 → 按同一指纹写入门禁白名单（confirm_by_key），并在后台预热连接，
  让发起确认的那次工具调用重试时直接可用；拒绝 → 本会话禁用，不落盘。
"""
from __future__ import annotations

import threading
from typing import Optional

from loguru import logger
from PyQt5.QtCore import QObject, Qt, QThread, QTimer, pyqtSignal

_bridge: Optional["_ConfirmBridge"] = None
_bridge_lock = threading.Lock()
_bars: dict = {}


class _ConfirmBridge(QObject):
    """跨线程信号桥：requested 恒以排队方式投递到 GUI 线程。"""

    requested = pyqtSignal(str, str)

    def __init__(self) -> None:
        super().__init__()
        self.requested.connect(self._on_request, Qt.QueuedConnection)

    def _on_request(self, name: str, key: str) -> None:
        if key in _bars:
            logger.debug(f"[MCP] '{name}' 确认条已存在，跳过重复弹条")
            return
        try:
            from PyQt5.QtWidgets import QApplication, QHBoxLayout, QWidget
            from qfluentwidgets import (
                InfoBar,
                InfoBarIcon,
                InfoBarPosition,
                PrimaryPushButton,
                PushButton,
            )

            from app.core.tools.mcp_lsp_safety import confirm_by_key
            from app.widgets.tab_manager_window import TabManagerWindow

            parent = TabManagerWindow.get_instance() or QApplication.activeWindow()
            if parent is None:
                logger.warning(f"[MCP] '{name}' 需确认启动，但当前没有可用窗口承载确认条")
                return

            cfg = server_config(name)
            cmd = str(cfg.get("command", "") or "")
            cmd_args = " ".join(str(a) for a in (cfg.get("args") or []))
            infobar = InfoBar(
                icon=InfoBarIcon.WARNING,
                title=f"MCP 安全确认: {name}",
                content=(
                    f"command: {cmd}\n"
                    f"args: {cmd_args}\n"
                    "该服务器来自非内置源（用户级插件），确认后将绑定以上启动配置；"
                    "配置变更需重新确认。"
                ),
                orient=Qt.Vertical,
                isClosable=False,
                duration=-1,
                position=InfoBarPosition.BOTTOM,
                parent=parent,
            )
            _bars[key] = infobar

            container = QWidget()
            layout = QHBoxLayout(container)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(8)

            def _allow() -> None:
                confirm_by_key(key, allow=True)
                _bars.pop(key, None)
                infobar.close()
                warm_connect(name)

            def _deny() -> None:
                confirm_by_key(key, allow=False)
                _bars.pop(key, None)
                infobar.close()

            btn_allow = PrimaryPushButton("允许启动")
            btn_allow.setFixedWidth(90)
            btn_allow.clicked.connect(_allow)
            layout.addWidget(btn_allow)

            btn_deny = PushButton("本次拒绝")
            btn_deny.setFixedWidth(90)
            btn_deny.clicked.connect(_deny)
            layout.addWidget(btn_deny)

            infobar.widgetLayout.addWidget(container, 0, Qt.AlignRight)
            infobar.destroyed.connect(lambda *_: _bars.pop(key, None))
            infobar.show()
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[MCP] 弹确认条失败（{name}）: {e}")


def install() -> bool:
    """建立信号桥，必须由主线程调用（重复调用幂等）。

    非主线程调用时推迟到下一轮事件循环重试一次；宿主尚无事件循环则放弃，
    此时 request_mcp_confirm() 会返回 False，调用方按原有文案降级。
    """
    global _bridge
    if _bridge is not None:
        return True
    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        return False
    if QThread.currentThread() is not app.thread():
        QTimer.singleShot(0, install)
        return False
    with _bridge_lock:
        if _bridge is None:
            _bridge = _ConfirmBridge()
    return True


def request_mcp_confirm(name: str, key: str) -> bool:
    """任意线程可调：请求弹出确认条。桥未建立时返回 False。"""
    bridge = _bridge
    if bridge is None:
        return False
    try:
        bridge.requested.emit(name, key)
        return True
    except Exception as e:  # noqa: BLE001
        logger.debug(f"[MCP] 确认条投递失败（{name}）: {e}")
        return False


def server_config(name: str) -> dict:
    """按服务器名取配置（含 _source，用于展示与指纹推导）。"""
    try:
        from app.plugins.managers.plugin_manager import PluginManager

        pm = PluginManager.get_instance()
        servers = pm.get_mcp_servers() if pm.is_initialized() else []
    except Exception as e:  # noqa: BLE001
        logger.debug(f"[MCP] 读取服务器配置失败（{name}）: {e}")
        return {}
    return next((s for s in servers if s.get("name") == name), {})


def warm_connect(name: str) -> None:
    """确认放行后在后台临时开启，省掉下一次工具调用的等待。

    必须走 enable_ephemeral：它登记 _ephemeral，连接才不会被
    disconnect_missing 当作孤儿清掉（config.enabled 仍是 false）。
    """

    def _worker() -> None:
        try:
            from app.tools.mcp_tools import MCPClientManager

            ok, payload = MCPClientManager.get_instance().enable_ephemeral(name)
            if not ok:
                logger.debug(f"[MCP] 确认后预热连接 {name} 未完成: {payload}")
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[MCP] 确认后预热连接 {name} 失败: {e}")

    threading.Thread(target=_worker, name="mcp-confirm-warm", daemon=True).start()
