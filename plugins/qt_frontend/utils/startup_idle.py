"""把启动期唯一一次常驻对象冻结安排在操作间隙。"""

import gc
from collections.abc import Callable

from PyQt5.QtCore import QElapsedTimer, QEvent, Qt, QTimer
from PyQt5.QtWidgets import QApplication

_INPUT_EVENTS = frozenset(
    (
        QEvent.Type.KeyPress,
        QEvent.Type.InputMethod,
        QEvent.Type.Wheel,
        QEvent.Type.NativeGesture,
        QEvent.Type.MouseButtonPress,
        QEvent.Type.MouseButtonRelease,
        QEvent.Type.TouchUpdate,
    )
)


def _defer_automatic_full_gc() -> Callable[[], None]:
    """为启动空闲回收留出一个老年代周期，不暂停垃圾回收。"""
    young, middle, old = gc.get_threshold()
    # 保留定制阈值及不使用第三个阈值的解释器。模型目录加载和首批建卡
    # 容易一起撞上全代回收，默认设置下最多多等十次中间代回收。
    pending = old == 10
    if pending:
        gc.set_threshold(young, middle, old * 2)

    def restore() -> None:
        nonlocal pending
        if not pending:
            return
        pending = False
        first, second, current = gc.get_threshold()
        if current == old * 2:
            gc.set_threshold(first, second, old)

    return restore


class StartupFreezeTimer(QTimer):
    """保留启动八秒的下限，短暂观察输入和插件重载，最多额外等四秒。随主窗销毁。"""

    START_MS = 8000
    QUIET_MS = 400
    MAX_WAIT_MS = 4000

    def __init__(self, window, callback: Callable[[], None], *, reload_idle_ms: Callable[[], int | None] | None = None):
        super().__init__(window)
        self._callback = callback
        self._reload_idle_ms = reload_idle_ms
        self._current_window = window.get_current_window
        self._elapsed = QElapsedTimer()
        self._last_input = 0
        self.setSingleShot(True)
        self.setTimerType(Qt.TimerType.PreciseTimer)
        self.timeout.connect(self._check)
        self.start(self.START_MS)
        self._restore_gc = _defer_automatic_full_gc()
        # 主窗在计时结束前关闭时也要还原。闭包不能持有窗口或计时器。
        self.destroyed.connect(self._restore_gc)

    def eventFilter(self, a0, a1):
        obj, event = a0, a1
        if event is None:
            return False
        kind = event.type()
        if kind in _INPUT_EVENTS or (kind == QEvent.Type.Resize and obj is self.parent()):
            self._last_input = self._elapsed.elapsed()
        return False

    def _check(self):
        app = QApplication.instance()
        if not isinstance(app, QApplication):
            return
        if not self._elapsed.isValid():
            self._elapsed.start()
            app.installEventFilter(self)
            self.start(self.QUIET_MS)
            return

        elapsed = self._elapsed.elapsed()
        remaining = self.MAX_WAIT_MS - elapsed
        active = self._current_window()
        if app.mouseButtons() != Qt.MouseButton.NoButton or getattr(active, "_is_streaming", False):
            self._last_input = elapsed
        wait = self.QUIET_MS - (elapsed - self._last_input)
        # 只在启动维护计时器触发时取样，避免为每次保存增加 Qt 信号或重启定时器。
        if self._reload_idle_ms is not None and remaining > 0:
            idle = self._reload_idle_ms()
            if idle is not None:
                wait = max(wait, self.QUIET_MS - idle)
        if wait > 0 and remaining > 0:
            self.start(min(wait, remaining))
            return

        # 在全代回收前摘掉过滤器，不给后续事件增加常驻开销。
        app.removeEventFilter(self)
        self._restore_gc()
        self.deleteLater()
        self._callback()
