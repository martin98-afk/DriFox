"""可休眠的独立服务。每代保留一份不交给插件的源码快照，唤醒时不从开发目录取代码。"""

from __future__ import annotations

import tempfile
import time
from pathlib import Path


class ServiceImage:
    def __init__(self, path, ids, timeout, sandbox, *, wasi_root=None, wasi_lifetime=None):
        from .process_service import _copy

        self.temp = tempfile.TemporaryDirectory(prefix="drifox-image-")
        self.path = Path(self.temp.name)
        self.ids = ids
        self.timeout = timeout
        self.sandbox = sandbox
        self.wasi_root = wasi_root
        self.wasi_lifetime = wasi_lifetime
        self.generation = 0
        self.active = None
        self.checkpoint = None
        self.last_used = 0.0
        self.starts = 0
        self.sleeps = 0
        self.closed = False
        self.stateful = False
        self.failures = []
        try:
            _copy(path, self.path, "services", private=sandbox == "wasi")
            if not (self.path / "services/__init__.py").is_file():
                raise ValueError("缺少服务入口")
        except BaseException:
            self.close()
            raise

    def available(self):
        return not self.closed and (self.active is None or self.active.process.is_alive())

    def wake(self, *, probe=True):
        from ._service_worker import serve_restricted
        from .process_service import _Worker

        if self.closed:
            raise RuntimeError("服务已撤销")
        if self.active is not None:
            return
        if self.sandbox == "wasi":
            if self.wasi_root is None:
                raise PermissionError("未配置 WASI 运行时")
            worker = _Worker(
                self.path, self.ids, self.timeout, wasi_root=self.wasi_root, wasi_lifetime=self.wasi_lifetime
            )
        else:
            worker = _Worker(self.path, self.ids, self.timeout, entry=serve_restricted if self.sandbox else None)
        try:
            if self.checkpoint is not None:
                worker.call("restore", *self.checkpoint)
            if probe:
                worker.call("health")
        except BaseException:
            worker.close()
            raise
        self.checkpoint = None
        self.starts += 1
        self.last_used = time.monotonic()
        self.stateful = worker.stateful
        self.active = worker

    def sleep(self):
        if self.active is None:
            return
        self.checkpoint = self.active.call("checkpoint")
        worker, self.active = self.active, None
        self.sleeps += 1
        worker.close()

    def call(self, operation, *args):
        if self.active is None and operation == "dump":
            return self.checkpoint
        if self.active is None and operation == "restore":
            self.checkpoint = args
            return
        if self.active is None and operation == "health":
            self.wake()
            return
        if self.active is None:
            raise RuntimeError("服务尚未唤醒")
        return self.active.call(operation, *args)

    def request(self, data):
        if self.active is None:
            raise RuntimeError("服务尚未唤醒")
        try:
            return self.active.request(data)
        finally:
            self.last_used = time.monotonic()

    def can_restart(self, limit):
        now = time.monotonic()
        self.failures = [when for when in self.failures if now - when < 60]
        if len(self.failures) >= limit:
            return False
        self.failures.append(now)
        if self.active is not None:
            self.active.close()
            self.active = None
        return True

    def close(self):
        self.closed = True
        if self.active is not None:
            self.active.close()
            self.active = None
        self.temp.cleanup()
