# -*- coding: utf-8 -*-
"""将 MCP 启动请求交给 Qt 主线程；每张确认条只回答创建它的请求。"""

import asyncio
import json
from threading import Timer
from concurrent.futures import Future, InvalidStateError

from loguru import logger
from PyQt5 import sip
from PyQt5.QtCore import QObject, Qt, QThread, pyqtSignal, pyqtSlot
from PyQt5.QtWidgets import QApplication, QWidget
from ..qt.info_bar import InfoBar, InfoBarIcon, InfoBarPosition
from ..qt.controls import PushButton
from .flow_layout import FlowLayout


class _ConfirmBridge(QObject):
    requested = pyqtSignal(str, object, str, object)
    dismissed = pyqtSignal(object)
    failed = pyqtSignal(str, str, object)

    def __init__(self, parent):
        super().__init__(parent)
        self._bars = {}
        self._failures = {}
        self.failed.connect(self._show_failure, Qt.QueuedConnection)
        self.requested.connect(self._show, Qt.QueuedConnection)
        self.dismissed.connect(self._close, Qt.QueuedConnection)
        parent.aboutToQuit.connect(self._cancel_all)

    @pyqtSlot()
    def _retire_bar(self):
        # 闭包会在 Qt 延迟销毁通知时回调已析构的桥。使用绑定槽，桥销毁时由 Qt 自动断开。
        source = self.sender()
        for name, bar in list(self._failures.items()):
            if bar is source or sip.isdeleted(bar):
                self._failures.pop(name, None)
        for reply, bar in list(self._bars.items()):
            if bar is source or sip.isdeleted(bar):
                self._bars.pop(reply, None)
                try:
                    reply.set_result(None)
                except InvalidStateError:
                    pass  # 已经答复或请求已撤销

    def _show_failure(self, name, hint, recovery):
        from .tab_manager_window import TabManagerWindow

        parent = TabManagerWindow.get_instance() or QApplication.activeWindow()
        if parent is None or name in self._failures:
            return

        bar = InfoBar(
            icon=InfoBarIcon.WARNING,
            title=f"MCP「{name}」连接失败",
            content=hint,
            orient=Qt.Vertical,
            isClosable=True,
            duration=15000,
            position=InfoBarPosition.BOTTOM,
            parent=parent,
        )
        bar.titleLabel.setTextFormat(Qt.PlainText)
        bar.contentLabel.setTextFormat(Qt.PlainText)
        self._failures[name] = bar
        bar.closedSignal.connect(self._retire_bar)
        bar.destroyed.connect(self._retire_bar)

        def inspect():
            from ..ui_plugin_registry import UIPluginRegistry

            try:
                registry = UIPluginRegistry.get_instance()
                registry.reveal_floating_card("capability-manager")
                page = registry.get_floating_card_widget("capability-manager")
                if page is not None:
                    if isinstance(parent, TabManagerWindow):
                        parent.dismiss_settings_overlay()
                    page.open_mcp_server(name)
                    if recovery:
                        page.start_mcp_recovery(name, recovery)
                    bar.close()
            except Exception:
                logger.exception("[MCP] 无法打开服务设置")
                bar.contentLabel.setText("请在能力管理 → MCP 中检查该服务。")

        labels = {"oauth": "去授权", "key": "获取 API Key", "input": "填写 API Key"}
        button = PushButton(labels[recovery.action] if recovery else "检查设置", bar)
        button.clicked.connect(inspect)
        bar.widgetLayout.addWidget(button, 0, Qt.AlignRight)
        bar.show()

    def _cancel_all(self):
        for reply in list(self._bars):
            reply.cancel()

    def _close(self, reply):
        bar = self._bars.pop(reply, None)
        if bar is not None:
            bar.close()

    def _show(self, name, argv, source, reply):
        from .tab_manager_window import TabManagerWindow

        if reply.done():
            return

        def answer(decision):
            try:
                reply.set_result(decision)
            except InvalidStateError:
                pass  # 超时或断开连接已经撤销了请求

        try:
            parent = TabManagerWindow.get_instance() or QApplication.activeWindow()
            if parent is None:
                answer(None)
                return
            bar = InfoBar(
                icon=InfoBarIcon.WARNING,
                title="允许启动 MCP 服务？",
                content=f"{name} · 来源：{source or '外部配置'}\n启动参数：{json.dumps(argv, ensure_ascii=False)}",
                orient=Qt.Vertical, isClosable=False, duration=-1,
                position=InfoBarPosition.BOTTOM, parent=parent,
            )
            bar.titleLabel.setTextFormat(Qt.PlainText)
            bar.contentLabel.setTextFormat(Qt.PlainText)
            self._bars[reply] = bar

            bar.closedSignal.connect(self._retire_bar)
            bar.destroyed.connect(self._retire_bar)
            buttons = QWidget(bar)
            layout = FlowLayout(buttons, alignment=Qt.AlignRight)
            for label, decision in (("本次拒绝", "deny"), ("仅允许这次", "once"), ("始终允许此命令和参数", "always")):
                button = PushButton(label, buttons)
                button.clicked.connect(lambda _, choice=decision: answer(choice))
                button.setMinimumWidth(button.sizeHint().width())
                layout.addWidget(button)
            bar.widgetLayout.addWidget(buttons)
            bar.show()
        except Exception as exc:
            logger.warning(f"[MCP] 无法显示 {name} 的启动确认：{exc}")
            answer(None)


_bridge: _ConfirmBridge | None = None


def install() -> bool:
    global _bridge
    app = QApplication.instance()
    if app is None or QThread.currentThread() is not app.thread():
        return False
    if _bridge is None:
        _bridge = _ConfirmBridge(app)
    return True


def notify_connection_failure(name: str, hint: str, recovery=None) -> None:
    """提示用户自行检查，不阻塞工具线程，也不代替启动授权。"""
    if _bridge is not None:
        _bridge.failed.emit(name, hint, recovery)


def begin_mcp_launch(name, argv, source, done):
    """跨进程确认的宿主入口：不允许调用者提供审批结果。"""
    bridge = _bridge
    if bridge is None or not callable(done):
        return None
    if not isinstance(name, str) or not isinstance(argv, list) or not all(isinstance(arg, str) for arg in argv):
        return None
    reply = Future()
    deadline = Timer(120, reply.cancel)
    deadline.daemon = True

    def settled(future):
        deadline.cancel()
        try:
            decision = None if future.cancelled() else future.result()
            done(decision)
        except Exception as exc:
            logger.debug(f"[MCP] 确认回执的连接已失效: {type(exc).__name__}")
        finally:
            bridge.dismissed.emit(reply)

    reply.add_done_callback(settled)
    deadline.start()
    bridge.requested.emit(name, list(argv), str(source or ""), reply)
    return reply.cancel


async def ask_mcp_launch(name: str, argv: list, source: str | None) -> str | None:
    bridge = _bridge
    if bridge is None:
        return None
    reply = Future()
    try:
        bridge.requested.emit(name, list(argv), source or "", reply)
        return await asyncio.wrap_future(reply)
    finally:
        reply.cancel()
        try:
            bridge.dismissed.emit(reply)
        except RuntimeError:
            pass  # 主窗口已经退出
