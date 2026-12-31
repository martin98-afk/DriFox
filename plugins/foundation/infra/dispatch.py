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
from types import MethodType
from typing import overload

from loguru import logger

from drifox_zero import turns


def is_owner_thread() -> bool:
    return threading.current_thread() is threading.main_thread()


def _deliver(callback, *args):
    try:
        callback(*args)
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
        self._compact_at = 128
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
            # 部分投递后适配器也可能报错。两边保留同一个一次性句柄，重试不会重复执行。
            try:
                self._ready = deque(
                    callback if isinstance(callback, Deadline) else Deadline(callback) for callback in self._ready
                )
                for callback in self._ready:
                    adapter.post(callback)
                for due, _, callback in sorted(self._timers):
                    if callback.active:
                        adapter.schedule(max(0, round((due - time.monotonic()) * 1000)), callback)
            except BaseException:
                self._adapter = None
                raise
            self._ready.clear()
            self._timers.clear()

        def detach():
            with self._condition:
                if self._adapter is adapter:
                    self._adapter = None

        return detach

    def post(self, callback):
        if version := turns.current():
            callback = partial(version.run, callback)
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
                # 防抖任务反复重排时，已取消的长定时器可能在堆中停留数小时。
                # 堆增长一倍才检查一次，不限制仍有效的定时器数量。
                if len(self._timers) >= self._compact_at:
                    self._timers = [entry for entry in self._timers if entry[2].active]
                    heapq.heapify(self._timers)
                    self._compact_at = max(128, 2 * len(self._timers))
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
        deadline = None if timeout_ms is None else time.monotonic() + timeout_ms / 1000
        while not ready():
            # 本轮回调也可能安装桌面适配器。继续驱动接管后的队列，保留原始超时。
            if self._adapter is not None:
                remaining = None if deadline is None else max(0, round((deadline - time.monotonic()) * 1000))
                return self._adapter.wait(ready, remaining)
            with self._condition:
                now = time.monotonic()
                if deadline is not None and deadline <= now:
                    return False
                while self._timers:
                    due, _, handle = self._timers[0]
                    if handle.active and due > now:
                        break
                    heapq.heappop(self._timers)
                    if handle.active:
                        self._ready.append(handle)
                if not self._ready:
                    # 信号处理器或外部 stop_event 也能结束空闲中的服务。
                    delay = min(0.1, deadline - now) if deadline is not None else 0.1
                    if self._timers:
                        delay = min(delay, self._timers[0][0] - now)
                    self._condition.wait(delay)
                    continue
                callback = self._ready.popleft()
            _deliver(callback)
        return True

    def alive(self, owner):
        return self._adapter is None or self._adapter.alive(owner)

    def watch_destroyed(self, owner, callback):
        bind = getattr(self._adapter, "watch_destroyed", None)
        if bind is not None:
            bind(owner, callback)
        else:
            owner.destroyed.connect(callback)


main_loop = MainLoop()
post = main_loop.post
call_later = main_loop.later
wait_for = main_loop.wait
attach = main_loop.attach
alive = main_loop.alive
watch_destroyed = main_loop.watch_destroyed


class Event:
    """每个发布者独立持有通道。订阅方可选择同步处理或在主线程处理。"""

    def __set_name__(self, owner, name):
        self._name = name

    @overload
    def __get__(self, instance: None, owner: type) -> Event: ...

    @overload
    def __get__(self, instance: object, owner: type) -> Channel: ...

    def __get__(self, instance, owner):
        if instance is None:
            return self
        channel = Channel()
        return vars(instance).setdefault(self._name, channel)


def _argument_limit(callback):
    """普通 Python 槽可直接读取参数个数，装饰器和可调用对象仍遵循签名协议。"""
    bound = inspect.ismethod(callback)
    fn = callback.__func__ if bound else callback
    if inspect.isfunction(fn) and not hasattr(fn, "__wrapped__") and not hasattr(fn, "__signature__"):
        code = fn.__code__
        if code.co_flags & inspect.CO_VARARGS:
            return None
        if not bound or code.co_argcount:
            return code.co_argcount - int(bound)
    try:
        parameters = inspect.signature(callback).parameters.values()
        if not any(p.kind == p.VAR_POSITIONAL for p in parameters):
            return sum(p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD) for p in parameters)
    except (ValueError, TypeError):
        pass
    return None


class Subscription:
    def __init__(self, callback, mode, owner_thread, channel=None):
        self.active = True
        self.mode = mode
        self.owner_thread = owner_thread
        self._limit = _argument_limit(callback)
        self._target = None
        self._function = None
        if inspect.ismethod(callback):
            try:
                # 控件随滚动和关页释放。弱回调不能反向保活通道或订阅自身。
                cleanup = None
                if channel is not None:
                    owner = weakref.ref(channel)
                    token = weakref.ref(self)

                    def released(_):
                        bus, sub = owner(), token()
                        if bus is not None and sub is not None:
                            bus.disconnect(sub)

                    cleanup = released

                # 析构时回调自身可能释放最后一份订阅。分别弱持有函数和实例，
                # 避免解释器清理期间 WeakMethod 的内部自引用先于回调失效。
                self._target = weakref.ref(callback.__self__, cleanup)
                self._function = weakref.ref(callback.__func__, cleanup)
            except TypeError:
                self._target = None
                self._function = callback
        else:
            self._function = callback

    def _retire(self):
        # 已投递的通知只保留句柄，不应继续保活闭包捕获的窗口和会话。
        self.active = False
        self._function = None
        self._target = None

    def resolve(self):
        target, function = self._target, self._function
        if target is None or function is None:
            return function
        owner, fn = target(), function()
        return MethodType(fn, owner) if owner is not None and fn is not None else None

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
        self._listeners = {}  # 保留连接顺序，按订阅句柄常数时间撤销

    def connect(self, callback, *, mode="auto"):
        if mode not in ("auto", "queued", "direct") or not callable(callback):
            raise ValueError("无效的事件订阅")
        sub = Subscription(callback, mode, is_owner_thread(), self)
        with self._lock:
            self._listeners[sub] = None
        return sub

    def has_listeners(self, callback=None):
        with self._lock:
            listeners = tuple(self._listeners)
        return any(fn is not None and (callback is None or callback == fn) for fn in (s.resolve() for s in listeners))

    def disconnect(self, target=None):
        with self._lock:
            if isinstance(target, Subscription):
                if target in self._listeners:
                    del self._listeners[target]
                    target._retire()
                return
            # 解析弱方法时可能同步触发接收者析构和撤销。
            for sub in tuple(self._listeners):
                fn = sub.resolve()
                if target is None or fn is None or fn == target:
                    self._listeners.pop(sub, None)
                    sub._retire()

    def emit(self, *args):
        with self._lock:
            listeners = tuple(self._listeners)
        if not listeners:
            return
        on_owner = is_owner_thread()
        for sub in listeners:
            if not sub.active:
                continue
            # 绑定方法随接收者销毁自动退订，直到实际投递时才解析一次。
            if sub.mode == "queued" or (sub.mode == "auto" and sub.owner_thread and not on_owner):
                post(partial(sub.deliver, args))
            else:
                _deliver(sub.deliver, args)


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
    # 热重载前已创建的实例没有新字段，仍需串行化启动。
    _worker_start_lock = threading.Lock()

    def __init__(self):
        self._worker_stop = threading.Event()
        self._worker_start_lock = threading.Lock()
        self.mark_active()
        self._worker_thread = None
        self._worker_running = False

    def start(self):
        with self._worker_start_lock:
            if self._worker_running:
                return
            version = turns.current()
            thread = threading.Thread(
                target=version.run if version else self._execute,
                args=(self._execute,) if version else (),
                name=type(self).__name__,
                daemon=True,
            )
            previous = self._worker_thread
            self._worker_stop.clear()
            self._worker_thread = thread
            self._worker_running = True
            try:
                thread.start()
            except BaseException:
                # 不发布未启动的线程，否则退出路径的 wait() 会对它调用 join()。
                self._worker_thread = previous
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
        with self._worker_start_lock:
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
        if version := turns.current():
            return self._executor.submit(version.run, task.run)
        return self._executor.submit(task.run)


tasks = TaskPool()


def frontend_attached():
    return main_loop._adapter is not None
