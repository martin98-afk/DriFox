# -*- coding: utf-8 -*-
"""
单实例守护 - 确保程序只运行一个实例
重复启动时，通过 IPC 通知已有实例显示窗口
"""
import hashlib
import os
import time
from typing import Optional

from loguru import logger
from PyQt5.QtCore import QDir, QLockFile, QObject, QSharedMemory, QTimer, pyqtSignal
from PyQt5.QtNetwork import QLocalServer, QLocalSocket


class SingleInstanceGuard(QObject):
    """
    单实例守护，确保程序只运行一个实例。

    工作流程：
    1. 首次启动先持有进程锁，保留旧版共享内存标记，再启动 QLocalServer 监听
    2. 二次启动通过 QLocalSocket 发送 "show" 命令
    3. 主实例收到命令 → 发出 show_requested 信号 → 窗口激活

    注意：必须在 QApplication 创建之后使用（依赖 QtNetwork）
    """

    show_requested = pyqtSignal()

    def __init__(self, app_name: str = "Drifox"):
        super().__init__(parent=None)
        self._app_name = app_name
        temp = QDir.tempPath()
        short = "Drifox-" + hashlib.sha256(os.fsencode(app_name)).hexdigest()[:24]
        self._lock_file = QLockFile(os.path.join(temp, short + ".lock"))
        self._lock_file.setStaleLockTime(0)  # 桌面进程可以运行数天，存活期间不能按时长接管。
        # 保留常规名称，兼容旧版。Unix 域套接字限制的是包含临时目录的总字节数。
        self._server_name = f"{app_name}_SingleInstanceServer"
        if os.name == "posix" and len(os.fsencode(os.path.join(temp, self._server_name))) > 100:
            self._server_name = short
            if len(os.fsencode(os.path.join(temp, short))) > 100:
                self._server_name = f"/tmp/{short}-{os.getuid()}"
        elif len(self._server_name) > 200:
            self._server_name = short
        self._shared_memory: Optional[QSharedMemory] = None
        self._server: Optional[QLocalServer] = None
        self._is_first_instance = False

    def try_lock(self) -> bool:
        """
        尝试获取单实例锁

        Returns:
            True: 当前实例是第一个实例，可以继续启动
            False: 已有实例在运行
        """
        if self._is_first_instance:
            return True

        # 锁的归属不依赖通知服务是否已经监听，避免两个进程同时启动后台写入者。
        locked = self._lock_file.tryLock(0)
        if not locked and self._lock_file.error() == QLockFile.LockError.LockFailedError:
            return False
        if not locked:
            logger.warning("临时目录无法加锁，使用共享内存检查单实例")

        # 旧版没有文件锁，仍需检查它的共享内存和窗口通知服务。
        marker = QSharedMemory(f"{self._app_name}_SingleInstance")
        attached = marker.attach()
        if not attached and not marker.create(1):
            attached = marker.attach()
        if attached and (not locked or self._is_server_alive()):
            marker.detach()
            if locked:
                self._lock_file.unlock()
            return False
        if not locked and not marker.isAttached():
            logger.warning(f"单实例锁创建失败: {marker.error()}")
            return False

        self._shared_memory = marker if marker.isAttached() else None
        self._is_first_instance = True
        _register_current_guard(self)
        self._start_local_server()
        return True

    def request_show_window(self) -> None:
        """向已有实例发送显示窗口请求，然后退出"""
        socket = QLocalSocket()
        # 重复启动的进程可能早于第一个进程的 listen 到达，仍在原两秒预算内重试。
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            socket.connectToServer(self._server_name)
            if socket.waitForConnected(100):
                socket.write(b"show")
                socket.waitForBytesWritten(1000)
                socket.disconnectFromServer()
                logger.info("已通知运行中的实例显示窗口")
                return
            socket.abort()
            time.sleep(0.025)
        logger.warning(f"无法连接到运行中的实例: {socket.errorString()}")

    def _is_server_alive(self) -> bool:
        """
        验证之前实例的 IPC 服务器是否还活着。

        尝试连接 QLocalServer，如果连接成功说明进程确实在运行。
        如果连接失败（超时或拒绝），说明是残留锁。
        """
        server_name = self._server_name
        socket = QLocalSocket()
        socket.connectToServer(server_name)
        alive = socket.waitForConnected(1000)  # 1 秒超时
        if alive:
            socket.disconnectFromServer()
        return alive

    def _start_local_server(self) -> None:
        """启动本地服务器，监听其他实例的显示请求"""
        server_name = self._server_name

        # 移除可能残留的服务器（程序崩溃等场景）
        QLocalServer.removeServer(server_name)

        self._server = QLocalServer(self)
        if self._server.listen(server_name):
            logger.info(f"单实例 IPC 服务器已启动: {server_name}")
            self._server.newConnection.connect(self._on_new_connection)
        else:
            logger.warning(
                f"单实例 IPC 服务器启动失败: {self._server.errorString()}"
            )

    def _on_new_connection(self) -> None:
        """只登记读取回调，主窗口不能等待另一个进程写入。"""
        server = self._server
        while server is not None and server is self._server and server.hasPendingConnections():
            socket = server.nextPendingConnection()
            if socket is None:
                break
            socket.disconnected.connect(socket.deleteLater)
            socket.readyRead.connect(self._on_ready_read)
            timeout = QTimer(socket)
            timeout.setSingleShot(True)
            timeout.timeout.connect(socket.abort)
            timeout.start(1000)
            self._read_request(socket)
            if socket.state() == QLocalSocket.LocalSocketState.UnconnectedState:
                socket.deleteLater()

    def _on_ready_read(self) -> None:
        socket = self.sender()
        if isinstance(socket, QLocalSocket):
            self._read_request(socket)

    def _read_request(self, socket: QLocalSocket) -> None:
        if self._server is None or socket.parent() is not self._server or socket.bytesAvailable() < 4:
            return
        command = socket.readAll().data().strip()
        socket.disconnectFromServer()
        if command == b"show":
            self.show_requested.emit()

    def cleanup(self) -> None:
        """按监听、兼容标记、进程锁的顺序释放。重复清理不能影响新实例。"""
        global _CURRENT_GUARD
        if _CURRENT_GUARD is self:
            _CURRENT_GUARD = None
        if self._server is not None:
            self._server.close()
            self._server.deleteLater()
            self._server = None
        if self._shared_memory is not None:
            self._shared_memory.detach()
            self._shared_memory = None
        if self._lock_file.isLocked():
            self._lock_file.unlock()
        self._is_first_instance = False


# 当前进程持有的守护实例（try_lock 成功时登记），供自重启前主动放锁
_CURRENT_GUARD: Optional[SingleInstanceGuard] = None


def _register_current_guard(guard: SingleInstanceGuard) -> None:
    """登记本进程持有的单实例锁（内部用）。"""
    global _CURRENT_GUARD
    _CURRENT_GUARD = guard


def release_current_lock() -> None:
    """释放本进程持有的单实例锁（自重启场景必须调用）。

    背景：开启「单实例限制」后，重启时若旧进程还握着 QSharedMemory，新进程
    try_lock 会失败 → 走「通知已有实例显示窗口后退出」分支 → 用户看到点了重启
    结果程序直接没了。因此拉起新进程之前必须先放锁。
    """
    global _CURRENT_GUARD
    if _CURRENT_GUARD is None:
        return
    try:
        _CURRENT_GUARD.cleanup()
        logger.info("[single_instance] 自重启前已释放单实例锁")
    except Exception as e:
        logger.warning(f"[single_instance] 释放单实例锁失败（忽略）: {e}")
    finally:
        _CURRENT_GUARD = None
