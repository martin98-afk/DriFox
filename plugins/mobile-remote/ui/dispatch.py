"""HTTP 线程把宿主 UI 调用投递到 Qt 主线程，并取回结果。"""

from concurrent.futures import Future, TimeoutError
import threading

from PyQt5.QtCore import QObject, Qt, pyqtSignal


class HostDispatcher(QObject):
    requested = pyqtSignal(object, object, object)

    def __init__(self):
        super().__init__()
        self.requested.connect(self._run, Qt.QueuedConnection)

    def _run(self, future, fn, args):
        if not future.set_running_or_notify_cancel():
            return
        try:
            future.set_result(fn(*args))
        except Exception as exc:
            future.set_exception(exc)

    def call(self, fn, *args):
        if threading.current_thread() is threading.main_thread():
            return fn(*args)
        future = Future()
        self.requested.emit(future, fn, args)
        try:
            return future.result(timeout=6)
        except TimeoutError:
            if future.cancel():
                raise RuntimeError("桌面窗口正忙，请稍后重试") from None
            # 已开始的操作等待实际结果，避免误报失败导致重复发送。
            return future.result()
