"""把启动期唯一一次常驻对象冻结安排在操作间隙。"""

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


class StartupFreezeTimer(QTimer):
    """保留启动八秒的下限，短暂观察输入，最多额外等四秒。随主窗销毁。"""

    START_MS = 8000
    QUIET_MS = 400
    MAX_WAIT_MS = 4000

    def __init__(self, window, callback: Callable[[], None]):
        super().__init__(window)
        self._callback = callback
        self._current_window = window.get_current_window
        self._elapsed = QElapsedTimer()
        self._last_input = 0
        self.setSingleShot(True)
        self.setTimerType(Qt.TimerType.PreciseTimer)
        self.timeout.connect(self._check)
        self.start(self.START_MS)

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
        if wait > 0 and remaining > 0:
            self.start(min(wait, remaining))
            return

        # 在全代回收前摘掉过滤器，不给后续事件增加常驻开销。
        app.removeEventFilter(self)
        self.deleteLater()
        self._callback()
