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

import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from loguru import logger

_done = False


def _compile_chat_source(*sources: Path) -> None:
    """只为源码版补齐缺失或过期的首窗字节码，禁止在工作线程执行 Qt 模块。"""
    from importlib.util import cache_from_source

    try:
        pending = []
        for source in sources:
            try:
                cached = Path(cache_from_source(str(source)))
                if not source.is_file() or source.is_symlink():
                    continue
                if cached.is_file() and cached.stat().st_mtime_ns >= source.stat().st_mtime_ns:
                    continue
            except OSError:
                continue
            pending.append(str(source))
        if not pending:
            return
        # 按导入顺序让同一个独立解释器编译大文件。标准加载器仍会校验源码哈希，
        # 编译期间同秒等长保存也不会使旧代码生效。缺失文件不影响其余候选。
        import subprocess

        subprocess.run(
            [
                sys.executable,
                "-I",
                "-S",
                "-m",
                "compileall",
                "-qq",
                "-f",
                "--invalidation-mode",
                "checked-hash",
                "-o",
                str(sys.flags.optimize),
                *pending,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=5,
            check=True,
        )
    except Exception:
        # 只读目录、无子进程权限或写入中的源码均沿用正常导入路径。
        logger.debug("[Preheat] 预编译不可用，沿用同步导入", exc_info=True)


def warm_chat_bytecode() -> threading.Thread | None:
    if (
        getattr(sys, "frozen", False)
        or hasattr(sys, "_MEIPASS")
        or sys.dont_write_bytecode
        or sys.pycache_prefix
        or "plugins.qt_frontend.main_widget" in sys.modules
    ):
        return None
    # 壳窗口显示后，插件发现和数据库准备为这批同步导入留出了编译时间。
    # 只处理首窗必经模块，用户插件、热更新入口与按需打开的面板仍由原加载器管理。
    root = Path(__file__).parent.parent
    widgets = root / "widgets"
    sources = (
        widgets / "card_render_core.py",
        widgets / "card_viewers.py",
        widgets / "tab_panel.py",
        widgets / "message_card.py",
        root / "main_widget.py",
    )
    thread = threading.Thread(target=_compile_chat_source, args=sources, daemon=True, name="chat-bytecode")
    try:
        thread.start()
    except RuntimeError:
        return None
    return thread


def warm_render_imports() -> None:
    """只导入解析器和语法高亮模块。不构建窗口、不实例化线程私有的 Markdown 解析器。"""
    try:
        from . import diff_highlight  # noqa: F401
        from ..widgets import card_markdown  # noqa: F401
    except Exception:
        # 正常渲染路径会重新导入，保留原始异常定位。
        logger.debug("[Preheat] 解析模块预热失败", exc_info=True)


def _preheat_session_store():
    from ..dependencies import storage_store

    if not storage_store().is_initialized:
        raise RuntimeError("会话数据库初始化失败")


def _preheat_session_storage():
    from ..dependencies import session_hooks

    session_hooks.get_session_storage()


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
    run_startup_io(
        parent,
        _preheat_session_store,
        on_ready,
        on_error,
        name="session-db-open",
        status="正在检查或升级会话数据库，大型历史库可能需要一些时间…",
    )


def run_startup_io(
    parent,
    work: Callable[[], None],
    on_ready: Callable[[], None],
    on_error: Callable[[], None],
    *,
    name: str,
    status: str = "",
) -> None:
    """串行启动中的单项 I/O。完成信号只投递给仍存活的启动窗口。"""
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
    if status and hasattr(parent, "set_boot_status"):
        timer.setSingleShot(True)
        timer.timeout.connect(lambda: parent.set_boot_status(status))
        timer.start(1000)

    def execute():
        try:
            work()
        except Exception:
            logger.exception("[Preheat] 启动任务 {} 失败", name)
            success = False
        else:
            success = True
        try:
            startup.finished.emit(success)
        except RuntimeError:
            # 关闭启动窗口后，父对象与接收槽可能已被 Qt 销毁。
            return

    try:
        threading.Thread(target=execute, name=name, daemon=True).start()
    except RuntimeError:
        # 线程资源不足时仍可完成原有同步初始化。
        execute()
