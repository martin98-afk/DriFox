"""主线程通知投递桥。通知组自身负责在布局时剔除已经销毁的窗口。"""

import threading
from typing import Callable, Optional

from PyQt5.QtCore import QObject, pyqtSignal
from PyQt5.QtWidgets import QApplication


def install_guard() -> None:
    _ensure_dispatcher()


class _MainDispatcher(QObject):
    """主线程投递桥：signal 连自身 bound slot，跨线程 emit 自动排队"""

    _arrived = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        # 必须连 bound method：connect 到裸函数/lambda 时 PyQt 判定无接收者
        # 对象，跨线程 emit 会退化为发射线程直调，桥就白搭了
        self._arrived.connect(self._run)

    def _run(self, fn: Callable[[], None]) -> None:
        fn()


_dispatcher: Optional[_MainDispatcher] = None
_dispatcher_lock = threading.Lock()


def _ensure_dispatcher() -> bool:
    """确保投递桥就绪（只能在主线程创建，affinity 决定 queued 事件去向）"""
    global _dispatcher
    if _dispatcher is not None:
        return True
    with _dispatcher_lock:
        if _dispatcher is None:
            if QApplication.instance() is None:
                return False
            if threading.current_thread() is not threading.main_thread():
                return False
            _dispatcher = _MainDispatcher()
    return True


def post_to_main(fn: Callable[[], None]) -> bool:
    """把 fn 投递到主线程执行；返回是否成功入队

    桥未就绪且当前不在主线程时返回 False，调用方自行降级（记日志/放弃）。
    正常启动序列下 install_guard() 已在主线程预热桥，后台线程可直接投递。
    """
    if _dispatcher is None and not _ensure_dispatcher():
        return False
    _dispatcher._arrived.emit(fn)
    return True
