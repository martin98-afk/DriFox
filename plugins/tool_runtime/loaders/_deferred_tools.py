"""登记与执行分离。只持有宿主编译器在当前进程会话生成的函数体。"""

import marshal
import threading
import time
import weakref
import zlib
from types import FunctionType, MappingProxyType

_IDLE_SECONDS = 60.0
_lock = threading.Lock()
_pending = weakref.WeakSet()
_timer = None


def _schedule(delay):
    global _timer
    _timer = threading.Timer(delay, _sweep)
    _timer.name = "tool-body-release"
    _timer.daemon = True
    try:
        _timer.start()
    except RuntimeError:
        # 解释器关闭或无法再创建线程时，回收任务不能中断工具调用。
        _timer = None
        for item in tuple(_pending):
            item.expire(float("inf"))
        _pending.clear()


def _sweep():
    global _timer
    with _lock:
        now = time.monotonic()
        _timer = None
        for item in tuple(_pending):
            if item.expire(now):
                _pending.discard(item)
        if _pending:
            _schedule(_IDLE_SECONDS)


class DeferredTools:
    """每代独立的实现缓存。回收仅丢弃缓存引用，正在调用的帧继续持有自己的实现。"""

    def __init__(self, namespace, payloads):
        self._namespace = namespace
        self._payloads = MappingProxyType(payloads.copy())
        self._loaded = {}
        self._lock = threading.Lock()
        self._deadline = 0.0

    def __call__(self, name):
        with self._lock:
            first = not self._loaded
            fn = self._loaded.get(name)
            if fn is None:
                # 不访问文件系统，旧回合只能展开注册时校验的函数体。
                code = marshal.loads(zlib.decompress(self._payloads[name]))
                fn = FunctionType(code, self._namespace)
                self._loaded[name] = fn
            self._deadline = time.monotonic() + _IDLE_SECONDS
        if first:
            with _lock:
                _pending.add(self)
                if _timer is None:
                    _schedule(_IDLE_SECONDS)
        return fn

    def expire(self, now):
        with self._lock:
            if self._deadline > now:
                return False
            self._loaded.clear()
            return True

    def snapshot(self):
        with self._lock:
            return len(self._payloads), len(self._loaded)
