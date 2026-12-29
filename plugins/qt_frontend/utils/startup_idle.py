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
    """启动八秒后观察空闲。后台活动最多再等四秒，连续输入最多再等八秒。随主窗销毁。"""

    START_MS = 8000
    QUIET_MS = 400
    MAX_WAIT_MS = 4000
    INPUT_MAX_WAIT_MS = 8000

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
        if app.mouseButtons() != Qt.MouseButton.NoButton:
            self._last_input = elapsed
        # 流式输出和重载有各自的后台期限，不能覆盖最后一次真实输入的时间。
        # 到期后只等当前操作停下；持续按键或拖动也不能无限推迟全代回收。
        wait = min(self.QUIET_MS - (elapsed - self._last_input), self.INPUT_MAX_WAIT_MS - elapsed)
        remaining = self.MAX_WAIT_MS - elapsed
        if remaining > 0:
            if getattr(self._current_window(), "_is_streaming", False):
                wait = max(wait, min(self.QUIET_MS, remaining))
            if self._reload_idle_ms is not None:
                idle = self._reload_idle_ms()
                if idle is not None:
                    wait = max(wait, min(self.QUIET_MS - idle, remaining))
        if wait > 0:
            self.start(wait)
            return

        # 在全代回收前摘掉过滤器，不给后续事件增加常驻开销。
        app.removeEventFilter(self)
        self._restore_gc()
        self.deleteLater()
        # 打开历史不会启动新回合。此时全量回收会打断首屏绘制，紧接着的 freeze
        # 还会让消息卡的循环引用无法随切页回收。保留正常 GC，跳过这次可选冻结。
        window = self._current_window()
        if getattr(window, "_loading_session_id", "") or getattr(window, "_message_batch", None):
            return
        self._callback()
