"""进程的主线程任务与通知。默认由主线程驱动，桌面适配器可接管事件循环。"""

from __future__ import annotations

import heapq
import inspect
import itertools
import threading
import time
import weakref
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from functools import partial

from loguru import logger


def is_owner_thread() -> bool:
    return threading.current_thread() is threading.main_thread()


def _deliver(callback):
    try:
        callback()
    except Exception:
        logger.exception("主线程回调失败")


class Deadline:
    """一次性回调。取消立即释放闭包，已排队的回调执行前也会检查。"""

    def __init__(self, callback):
        self._callback = callback

    @property
    def active(self):
        return self._callback is not None

    def cancel(self):
        self._callback = None

    def __call__(self):
        callback, self._callback = self._callback, None
        if callback is not None:
            _deliver(callback)


class MainLoop:
    """命令行、IM 和嵌入式前端共享的串行队列。定时器不创建额外线程。"""

    def __init__(self):
        self._condition = threading.Condition()
        self._ready = deque()
        self._timers = []
        self._sequence = itertools.count()
        self._adapter = None

    def attach(self, adapter):
        """接管之前的待处理任务，只允许当前适配器撤销自己的绑定。"""
        if not is_owner_thread():
            raise RuntimeError("必须由主线程安装事件处理器")
        with self._condition:
            if self._adapter is not None:
                raise RuntimeError("主线程事件处理器已安装")
            self._adapter = adapter
            while self._ready:
                adapter.post(self._ready.popleft())
            while self._timers:
                due, _, callback = heapq.heappop(self._timers)
                adapter.schedule(max(0, round((due - time.monotonic()) * 1000)), callback)

        def detach():
            with self._condition:
                if self._adapter is adapter:
                    self._adapter = None

        return detach

    def post(self, callback):
        with self._condition:
            if self._adapter is not None:
                self._adapter.post(callback)
            else:
                self._ready.append(callback)
                self._condition.notify()
        return True

    def later(self, delay_ms, callback):
        handle = Deadline(callback)
        with self._condition:
            if self._adapter is not None:
                self._adapter.schedule(max(0, int(delay_ms)), handle)
            else:
                due = time.monotonic() + max(0, delay_ms) / 1000
                heapq.heappush(self._timers, (due, next(self._sequence), handle))
                self._condition.notify()
        return handle

    def wait(self, ready, timeout_ms=None):
        """在主线程处理回调直到条件满足。允许预处理在消息处理期间嵌套等待。"""
        if not is_owner_thread():
            raise RuntimeError("只有主线程能驱动事件循环")
        if ready():
            return True
        if self._adapter is not None:
            return self._adapter.wait(ready, timeout_ms)
        deadline = None if timeout_ms is None else time.monotonic() + timeout_ms / 1000
        while not ready():
            with self._condition:
                now = time.monotonic()
                if deadline is not None and deadline <= now:
                    return False
                while self._timers and self._timers[0][0] <= now:
                    self._ready.append(heapq.heappop(self._timers)[2])
                if not self._ready:
                    # 信号处理器或外部 stop_event 也能结束空闲中的服务。
                    delay = min(0.1, deadline-now) if deadline is not None else 0.1
                    if self._timers:
                        delay = min(delay, self._timers[0][0] - now)
                    self._condition.wait(delay)
                    continue
                callback = self._ready.popleft()
            _deliver(callback)
        return True

    def alive(self, owner):
        return self._adapter is None or self._adapter.alive(owner)


main_loop = MainLoop()
post = main_loop.post
call_later = main_loop.later
wait_for = main_loop.wait
attach = main_loop.attach
alive = main_loop.alive


class Event:
    """每个发布者独立持有通道。订阅方可选择同步处理或在主线程处理。"""

    def __set_name__(self, owner, name):
        self._name = name

    def __get__(self, instance, owner):
        if instance is None:
            return self
        channel = Channel()
        return vars(instance).setdefault(self._name, channel)


class Subscription:
    def __init__(self, callback, mode, owner_thread):
        self.active = True
        self.mode = mode
        self.owner_thread = owner_thread
        # 一些订阅者只关心变更本身，声明的参数可以少于事件的字段。
        self._limit = None
        try:
            parameters = inspect.signature(callback).parameters.values()
            if not any(p.kind == p.VAR_POSITIONAL for p in parameters):
                self._limit = sum(p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD) for p in parameters)
        except (ValueError, TypeError):
            pass
        self._target = None
        self._function = None
        if inspect.ismethod(callback):
            try:
                self._target = weakref.WeakMethod(callback)
            except TypeError:
                self._function = callback
        else:
            self._function = callback

    def resolve(self):
        return self._target() if self._target is not None else self._function

    def deliver(self, args):
        callback = self.resolve()
        if not self.active or callback is None:
            return
        owner = getattr(callback, "__self__", None)
        if owner is None or alive(owner):
            callback(*args[: self._limit])


class Channel:
    def __init__(self):
        self._lock = threading.RLock()
        self._listeners = []

    def connect(self, callback, *, mode="auto"):
        if mode not in ("auto", "queued", "direct") or not callable(callback):
            raise ValueError("无效的事件订阅")
        sub = Subscription(callback, mode, is_owner_thread())
        with self._lock:
            self._listeners.append(sub)
        return sub

    def has_listeners(self, callback=None):
        with self._lock:
            return any(fn is not None and (callback is None or callback == fn) for fn in (s.resolve() for s in self._listeners))

    def disconnect(self, target=None):
        with self._lock:
            for sub in self._listeners:
                fn = sub.resolve()
                if target is None or sub is target or fn is None or fn == target:
                    sub.active = False
            self._listeners[:] = [s for s in self._listeners if s.active]

    def emit(self, *args):
        with self._lock:
            listeners = tuple(self._listeners)
        for sub in listeners:
            if sub.resolve() is None:
                self.disconnect(sub)
                continue
            if sub.mode == "queued" or (sub.mode == "auto" and sub.owner_thread and not is_owner_thread()):
                post(partial(sub.deliver, args))
            else:
                _deliver(partial(sub.deliver, args))


class Timer:
    """主循环的可重排任务。重启会撤销先前一轮，释放拥有者后不会继续轮询。"""

    def __init__(self, callback, interval_ms=0, *, repeat=False):
        self._callback = callback
        self._interval = interval_ms
        self._repeat = repeat
        self._handle = None
        self._revision = 0

    @property
    def interval_ms(self):
        return self._interval

    @property
    def active(self):
        return self._handle is not None

    def stop(self):
        self._revision += 1
        if self._handle is not None:
            self._handle.cancel()
            self._handle = None

    def start(self, interval_ms=None):
        self.stop()
        if interval_ms is not None:
            self._interval = interval_ms
        if self._repeat and self._interval <= 0:
            raise ValueError("周期任务必须设置正间隔")
        revision = self._revision
        reference = weakref.ref(self)

        def tick():
            timer = reference()
            if timer is None or timer._revision != revision:
                return
            timer._handle = None
            try:
                timer._callback()
            finally:
                if timer._repeat and timer._revision == revision:
                    timer.start()

        self._handle = call_later(self._interval, tick)


class Worker:
    """一次运行一个后台任务，协作式停止，finished 在 run 退出后发布。"""

    started = Event()
    finished = Event()

    def __init__(self):
        self._worker_stop = threading.Event()
        self.mark_active()
        self._worker_thread = None
        self._worker_running = False

    def start(self):
        if self._worker_running:
            return
        self._worker_stop.clear()
        self._worker_running = True
        self._worker_thread = threading.Thread(target=self._execute, name=type(self).__name__, daemon=True)
        try:
            self._worker_thread.start()
        except BaseException:
            self._worker_running = False
            raise

    def mark_active(self):
        self.last_active = time.monotonic()

    def _execute(self):
        try:
            self.started.emit()
            self.run()
        finally:
            self._worker_running = False
            self.finished.emit()

    def run(self):
        raise NotImplementedError

    def wait(self, timeout_ms=None):
        thread = self._worker_thread
        if thread is None:
            return True
        if thread is threading.current_thread():
            return False
        thread.join(None if timeout_ms is None else max(0, timeout_ms) / 1000)
        return not thread.is_alive()

    def isRunning(self):
        return self._worker_running

    def isFinished(self):
        return self._worker_thread is not None and not self._worker_running

    def requestInterruption(self):
        self._worker_stop.set()

    def isInterruptionRequested(self):
        return self._worker_stop.is_set()

    def quit(self):
        self.requestInterruption()


class TaskPool:
    """Hook 和归档任务使用的线程池。线程按需创建。"""

    def __init__(self):
        self._executor = ThreadPoolExecutor(thread_name_prefix="drifox-task")

    def start(self, task):
        return self._executor.submit(task.run)


tasks = TaskPool()


def frontend_attached():
    return main_loop._adapter is not None
