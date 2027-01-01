"""首窗分批预热。文件 I/O 在后台执行，控件装配和进度回调留在 GUI 线程。"""

import sys
import threading
import time
from collections.abc import Callable, Generator
from functools import partial
from pathlib import Path
from weakref import ref

from loguru import logger
from PyQt5 import sip
from PyQt5.QtCore import QMetaObject, QObject, Qt, QTimer, pyqtSignal, pyqtSlot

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


class StartupActivation:
    """首窗创建期间的唤起请求合并一次，超时从最后一次请求算起。"""

    window = None
    _pending: QTimer | None = None

    def request(self):
        window = self.window
        if window is None:
            if self._pending is None:
                self._pending = QTimer()
                self._pending.setSingleShot(True)
                self._pending.timeout.connect(
                    lambda: logger.warning("[Main] 二次启动 show 请求超时（30s 内首窗未就绪），已放弃")
                )
            self._pending.start(30000)
            return
        if self._animation is not None:
            self._animation.reveal()
        window.show()
        window.activateWindow()
        window.raise_()
        if window.isMinimized():
            window.showNormal()

    def attach(self, window, animation):
        self.window, self._animation = window, animation
        timer, self._pending = self._pending, None
        if timer is not None and timer.isActive():
            timer.stop()
            self.request()


class StartupReady(QObject):
    """GUI 线程上的一次性就绪通知。保留布尔查询，亦可在空闲时挂起启动序列。"""

    _released = pyqtSignal()
    _ready = False

    def __call__(self) -> bool:
        return self._ready

    def when_ready(self, resume: Callable[[], None]) -> None:
        if self._ready:
            QTimer.singleShot(0, resume)
        else:
            self._released.connect(resume)

    @pyqtSlot()
    def set(self) -> None:
        if not self._ready:
            self._ready = True
            if self.receivers(self._released):
                QMetaObject.invokeMethod(self, "_released", Qt.ConnectionType.QueuedConnection)
            self.deleteLater()


def warm_chat_bytecode(*, ready: StartupReady | None = None) -> threading.Thread | None:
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

    def prepare():
        try:
            _compile_chat_source(*sources)
        finally:
            if ready is not None:
                try:
                    QMetaObject.invokeMethod(ready, "set", Qt.ConnectionType.QueuedConnection)
                except RuntimeError:
                    pass  # 已超时或退出，接收器已释放

    thread = threading.Thread(target=prepare, daemon=True, name="chat-bytecode")
    try:
        thread.start()
    except RuntimeError:
        return None
    return thread


def prepare_appearance_async(parent, ready: Callable[[], None]) -> None:
    """在主线程获取主题来源，后台读取文件，首次应用配色仍在主线程。"""
    from .theme_manager import theme_manager

    try:
        roots = None if theme_manager._themes_loaded else theme_manager._theme_source_dirs()
    except Exception:
        logger.debug("[Preheat] 主题来源尚未就绪，沿用首次访问加载", exc_info=True)
        roots = None
    catalog = None

    def read():
        nonlocal catalog
        if roots is not None:
            catalog = theme_manager._read_catalog(roots, force=True)

    def publish():
        # 若预读期间已有同步访问或显式刷新，不能用早先的快照覆盖。
        if catalog is not None and not theme_manager._themes_loaded:
            try:
                theme_manager._apply_catalog(catalog)
            except Exception:
                logger.debug("[Preheat] 主题预读结果不可用，沿用首次访问加载", exc_info=True)
        ready()

    run_startup_io(parent, read, publish, ready, name="startup-appearance")


def warm_render_imports() -> None:
    """只导入解析器和语法高亮模块。不构建窗口、不实例化线程私有的 Markdown 解析器。"""
    try:
        from . import diff_highlight  # noqa: F401
        from ..widgets import card_markdown  # noqa: F401
    except Exception:
        # 正常渲染路径会重新导入，保留原始异常定位。
        logger.debug("[Preheat] 解析模块预热失败", exc_info=True)


def prepare_window_modules(parent, modules):
    """后台准备解析器，GUI 线程分批导入内置控件，返回服务就绪后等待的步骤。"""
    ready = StartupReady(parent)
    retry = False

    def warm():
        nonlocal retry
        try:
            yield from modules()
        except Exception:
            # 预热时可能有依赖尚未就绪。正常启动路径再试一次，不让等待方永久挂起。
            retry = True
            logger.debug("[Preheat] 内置控件将等服务就绪后导入", exc_info=True)

    def start():
        run_startup_steps(parent, warm(), ready.set)

    run_startup_io(parent, warm_render_imports, start, start, name="render-imports")

    def complete():
        if not ready():
            yield ready.when_ready
        if retry:
            yield from modules()

    return complete()


def run_startup_steps(
    parent,
    steps: Generator[int | None | Callable[[Callable[[], None]], None], None, None],
    on_ready: Callable[[], None],
) -> None:
    """每个时间片最多 6ms。异步步骤可直接登记恢复回调，关窗后不继续装载。"""
    QTimer.singleShot(1, partial(_advance, parent, steps, on_ready))


def _advance(parent, steps, on_ready):
    if sip.isdeleted(parent) or not parent._opening_database:
        steps.close()
        return
    deadline = time.monotonic() + 0.006
    for delay in steps:
        if sip.isdeleted(parent) or not parent._opening_database:
            steps.close()
            return
        if callable(delay):
            from ..dispatch import _OwnerCleanup

            # 等待期间没有下一次定时检查，关窗必须主动关闭尚未完成的发现序列。
            cleanup = _OwnerCleanup(parent, steps.close)

            def resume():
                if not sip.isdeleted(parent) and cleanup.cancel():
                    parent.destroyed.disconnect(cleanup.run)
                    cleanup.deleteLater()
                    _advance(parent, steps, on_ready)

            delay(resume)
            return
        if delay or time.monotonic() >= deadline:
            QTimer.singleShot(delay or 1, partial(_advance, parent, steps, on_ready))
            return

    def finish():
        if not sip.isdeleted(parent) and parent._opening_database:
            on_ready()

    QTimer.singleShot(1, finish)


def _preheat_session_store():
    from ..dependencies import prepare_history

    if not prepare_history():
        raise RuntimeError("会话数据库初始化失败")


def _preheat_session_storage():
    from ..dependencies import session_queries

    session_queries()


def preheat_process_level(*, store_ready: bool = False) -> None:
    """进程级预热入口（主线程调用；进程内幂等）。"""
    global _done
    if _done:
        return
    _done = True
    t0 = time.perf_counter()
    try:
        # 桌面已在后台确认开库成功，避免在首窗前同步再发一次 IPC。
        if not store_ready:
            _preheat_session_store()
        _preheat_session_storage()
        logger.info(f"[Preheat] 进程级预热完成 {(time.perf_counter() - t0) * 1000:.0f}ms（会话存储与查询）")
    except Exception:  # noqa: BLE001
        _done = False
        # 预热失败不阻塞启动（首窗构造路径会自然重建这些单例）
        logger.exception("[Preheat] 进程级预热失败（降级为首窗构造路径）")


def open_session_store_async(parent, on_ready: Callable[[], None], on_error: Callable[[], None]) -> None:
    """后台等待会话存储就绪，插件注册和窗口构建留在 Qt 主线程。"""
    run_startup_io(
        parent,
        _preheat_session_store,
        on_ready,
        on_error,
        name="session-db-open",
        status="正在检查或升级会话数据库，大型历史库可能需要一些时间…",
    )


class _StartupIO(QTimer):
    """进度提示与接收槽共用一个生命周期。类定义不捕获单次启动的回调和窗口。"""

    finished = pyqtSignal(bool)

    def __init__(self, parent, on_ready, on_error, status):
        super().__init__(parent)
        self._callbacks = (on_error, on_ready)
        self.finished.connect(self.resume)
        if status and hasattr(parent, "set_boot_status"):
            self._status = status
            self.setSingleShot(True)
            self.timeout.connect(self._progress)
            self.start(1000)

    def _progress(self):
        parent = self.parent()
        update = getattr(parent, "set_boot_status", None)
        if update and getattr(parent, "_opening_database", True):
            update(self._status)

    @pyqtSlot(bool)
    def resume(self, success: bool) -> None:
        self.stop()
        self.deleteLater()
        if getattr(self.parent(), "_opening_database", True):
            self._callbacks[success]()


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
    # Qt 父链持有接收器。任务即使仍在等待 I/O，也不应在关窗后保留窗口回调。
    receiver = ref(_StartupIO(parent, on_ready, on_error, status))

    def execute():
        try:
            work()
        except Exception:
            logger.exception("[Preheat] 启动任务 {} 失败", name)
            success = False
        else:
            success = True
        try:
            if startup := receiver():
                startup.finished.emit(success)
        except RuntimeError:
            # 关闭启动窗口后，父对象与接收槽可能已被 Qt 销毁。
            return

    try:
        threading.Thread(target=execute, name=name, daemon=True).start()
    except RuntimeError:
        # 线程资源不足时仍可完成原有同步初始化。
        execute()
