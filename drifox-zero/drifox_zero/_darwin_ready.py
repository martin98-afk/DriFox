"""仅在 macOS 原生 kqueue 的短生命周期操作中合并唤醒。"""

import asyncio
import contextvars
import os
import selectors
import sys
import threading
import weakref

_local = threading.local()
_MAX_TURNS = 32
_MAX_IDLE = 16


def _release(reader, writer):
    try:
        os.close(writer)
    finally:
        os.close(reader)


class _Wake:
    """每个活跃循环至多一个可写通知。没有后续工作时恢复正常的阻塞轮询。"""

    def __init__(self, loop, selector):
        self.loop = weakref.ref(loop)
        self.ready = loop._ready
        self.turns = _MAX_TURNS
        self.idle = 0
        # 只有内部唤醒管道时无需等待网络响应。
        self.idle_limit = _MAX_IDLE if len(selector.get_map()) > 1 else 1
        reader, self.writer = os.pipe()
        # loop.close() 可在首次回调前丢弃整个就绪队列。
        self.release = weakref.finalize(self, _release, reader, self.writer)
        try:
            # 不把启动插件的 contextvars 带入共享的唤醒回调。
            contextvars.Context().run(loop.add_writer, self.writer, self.tick)
        except BaseException:
            self.release()
            raise

    def tick(self):
        self.turns -= 1
        self.idle = 0 if self.ready else self.idle + 1
        if not self.turns or self.idle >= self.idle_limit:
            self.close()

    def close(self):
        if not self.release.alive:
            return
        loop = self.loop()
        try:
            if loop is not None and not loop.is_closed():
                loop.remove_writer(self.writer)
        finally:
            self.release()


def _active(loop):
    ref = getattr(_local, "wake", None)
    if ref is not None and (wake := ref()) is not None and wake.loop() is loop and wake.release.alive:
        return wake
    return None


def wake_ready(loop):
    # 只读 CPython 的选择器类型和就绪队列，不改策略、任务工厂、调度顺序或套接字。
    if (
        sys.platform != "darwin"
        or sys.implementation.name != "cpython"
        or type(loop) is not asyncio.SelectorEventLoop
        or loop.get_debug()
        or loop.get_task_factory() is not None
        or not getattr(loop, "_ready", None)
    ):
        return
    selector = getattr(loop, "_selector", None)
    if type(selector) is not getattr(selectors, "KqueueSelector", None):
        return
    if wake := _active(loop):
        wake.turns = _MAX_TURNS
        wake.idle = 0
        return
    try:
        _local.wake = weakref.ref(_Wake(loop, selector))
    except OSError, ValueError, RuntimeError:
        # 描述符不足或平台不支持该通知时，继续使用原有调度。
        return


def stop_wake(loop):
    if wake := _active(loop):
        wake.close()
