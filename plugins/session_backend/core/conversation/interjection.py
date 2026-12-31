"""单次运行的投递许可。入队、推理注册与关闭共享同一把锁。"""

import threading
from contextlib import contextmanager


class InterjectionGate:
    def __init__(self, request_id):
        self.request_id = request_id
        self._lock = threading.RLock()
        self._closed = False
        self._interrupt = None
        self._recover = None

    def submit(self, expected, enqueue, recover):
        with self._lock:
            if self._closed or not expected or self.request_id != expected:
                return False
            if not enqueue():
                return False
            self._recover = recover
            if self._interrupt is not None:
                self._interrupt()
            return True

    @contextmanager
    def listening(self, interrupt, pending):
        # 先登记再补查：覆盖模型准备期间已入队的消息，不对每个 token 扫描队列。
        with self._lock:
            if self._interrupt is not None:
                raise RuntimeError("同一任务不能同时绑定两个主推理请求")
            if not self._closed and pending():
                interrupt()
            self._interrupt = interrupt
        try:
            yield
        finally:
            with self._lock:
                if self._interrupt is interrupt:
                    self._interrupt = None

    def close(self):
        with self._lock:
            self._closed = True
            self._interrupt = None
            recover, self._recover = self._recover, None
        # 包括预处理失败、Runtime 尚未创建、最后一次 pending() 与 close() 之间的投递。
        if recover is not None:
            recover()
