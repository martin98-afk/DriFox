# -*- coding: utf-8 -*-
"""preheat — 进程级预热（批5 壳先行配套）。

壳先行（TabManagerWindow.show() 先于首窗构造）把「可见但未就绪」窗口期拉长
到数百 ms，此间首窗构造的重头 I/O 会集中爆发。本模块把其中**进程级、无 UI
依赖**的两项提前到壳显示之后、首窗构造之前执行，缩短首窗构造阻塞：

- SessionStore 单例（启动时由工作线程提前打开，完整性检查与回填另行执行）
- `get_session_storage()`（StorageRegistry 活跃引擎激活）

曾经的第三项 `tool_classifier.get_all_tools()`（插件 tools 全量注册）已移出：
它会级联加载全部插件 tools/*.py（含 bs4 ~230ms，实测占 preheat 449~903ms
主体），现改由首窗后 DeferredTaskQueue 的 register_plugin_tools 任务执行
（main_widget，排在 create_new_session 之后），ToolRegistry.on_change 事件
自动补刷工具计数 UI。

⚠️ 刻意**不含** HistoryManager：其 get_instance 无锁（非线程安全）且 __init__
构造 QObject（必须主线程）——留原路径，见总纲 v2 批5 / T8 结论。

幂等：模块级 `_done` 标志，进程内只执行一次。
"""

import threading
import time
from collections.abc import Callable

from loguru import logger

_done = False


def _preheat_session_store():
    from app.core.store.session_store import SessionStore

    if not SessionStore.get_instance().is_initialized:
        raise RuntimeError("会话数据库初始化失败")


def _preheat_session_storage():
    from app.core.conversation.backend import get_session_storage

    get_session_storage()


def preheat_process_level() -> None:
    """进程级预热入口（主线程调用；进程内幂等）。"""
    global _done
    if _done:
        return
    _done = True
    t0 = time.perf_counter()
    try:
        _preheat_session_store()
        _preheat_session_storage()
        logger.info(
            f"[Preheat] 进程级预热完成 {(time.perf_counter() - t0) * 1000:.0f}ms（SessionStore/StorageRegistry）"
        )
    except Exception:  # noqa: BLE001
        # 预热失败不阻塞启动（首窗构造路径会自然重建这些单例）
        logger.exception("[Preheat] 进程级预热失败（降级为首窗构造路径）")


def open_session_store_async(parent, on_ready: Callable[[], None], on_error: Callable[[], None]) -> None:
    """只在线程中打开 SQLite。插件注册和窗口构建留在 Qt 主线程。"""
    from PyQt5.QtCore import QObject, QTimer, pyqtSignal, pyqtSlot

    class Startup(QObject):
        finished = pyqtSignal(bool)

        @pyqtSlot(bool)
        def resume(self, success: bool) -> None:
            timer.stop()
            self.deleteLater()
            if success:
                on_ready()
            else:
                on_error()

    startup = Startup(parent)
    # 接收槽属于 GUI 线程，默认 AutoConnection 会把工作线程发出的信号排入该线程。
    startup.finished.connect(startup.resume)
    timer = QTimer(startup)
    if hasattr(parent, "set_boot_status"):
        timer.setSingleShot(True)
        timer.timeout.connect(lambda: parent.set_boot_status("正在检查或升级会话数据库，大型历史库可能需要一些时间…"))
        timer.start(1000)

    def open_store():
        try:
            _preheat_session_store()
        except Exception:
            logger.exception("[Preheat] 会话数据库打开失败")
            success = False
        else:
            success = True
        try:
            startup.finished.emit(success)
        except RuntimeError:
            # 关闭启动窗口后，父对象与接收槽可能已被 Qt 销毁。
            return

    threading.Thread(target=open_store, name="session-db-open", daemon=True).start()
