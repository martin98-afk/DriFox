"""共享进程中的插件任务。入口、排队、执行、回调均受加载实例和授权控制。"""

from __future__ import annotations

import inspect
import marshal
import math
import sys
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from itertools import count
from typing import Any
from weakref import ref

from loguru import logger

from app.plugins.capabilities import metrics
from app.plugins.capabilities.injection import BoundResource, defer_activation

_MAX_PACKET = 4 * 1024 * 1024
_next = count(1)


def _limits(plugin):
    """只读已加载清单，避免为任务调度创建插件管理器或访问磁盘。"""
    module = sys.modules.get("app.plugins.managers.plugin_manager")
    manager = getattr(getattr(module, "PluginManager", None), "_instance", None)
    if manager is None or not plugin:
        return {}
    info = manager.get_plugin(plugin)
    manifest = getattr(info, "manifest", None)
    limits = manifest.get("task_limits") if isinstance(manifest, dict) else None
    return limits if isinstance(limits, dict) else {}


def _cap(limits, key, default):
    value = limits.get(key)
    return min(value, default) if type(value) is int and value > 0 else default


def _calculate(code, payload, limit):
    # 在子解释器内执行。只装入当前进程编译的函数，返回前先验证数据类型，避免回传任意对象。
    import marshal
    from types import FunctionType

    fn = FunctionType(marshal.loads(code), {"__name__": "__plugin_compute__"})
    value = fn(payload)
    if type(value) is not bytes:
        raise TypeError("task.compute 函数必须返回 bytes")
    if len(value) > limit:
        raise ValueError("task.compute 结果超过字节预算")
    return value


class _Interpreter:
    """每个计算线程只保留一个热解释器。切换加载实例或空闲退出时销毁。"""

    instance = None
    owner = None

    def execute(self, job):
        if getattr(sys, "frozen", False):
            # 打包宿主不依赖子解释器重新导入引导模块，执行前即选定路径，不重放已运行的计算。
            return _calculate(job.fn, job.payload, job.packet_limit)
        from concurrent import interpreters

        if self.owner != job.owner:
            self.close()
            self.instance = interpreters.create()
            self.owner = job.owner
        if job.stopped():
            return None
        assert self.instance is not None
        return self.instance.call(_calculate, job.fn, job.payload, job.packet_limit)

    def close(self):
        instance, self.instance, self.owner = self.instance, None, None
        if instance is not None:
            try:
                instance.close()
            except Exception:
                logger.exception("[Capability] 计算解释器释放失败")


class Task:
    """已交出的句柄只保留有界状态，完成后不再引用插件函数、计算数据或窗口。"""

    def __init__(self, plugin, name, generation, timeout):
        self.plugin = plugin
        self.name = str(name or "")[:60]
        self.task_id = f"{next(_next):012x}"
        self.generation = generation
        self._future = Future()
        self._cancel = threading.Event()
        self._deadline = time.monotonic() + timeout if timeout else None
        self._state = {"status": "running", "progress": "", "error": ""}
        self._stop: Callable[[], None] | None = None

    def expired(self):
        deadline = self._deadline
        return deadline is not None and time.monotonic() >= deadline

    def cancelled(self):
        return self._cancel.is_set() or self.expired()

    def progress(self, value):
        self._state["progress"] = str(value)[:1024]

    def cancel(self):
        self._cancel.set()
        if stop := self._stop:
            stop()
        return True

    def snapshot(self):
        result = dict(self._state, task_id=self.task_id, name=self.name, plugin=self.plugin, generation=self.generation)
        if result["status"] == "running" and self.expired():
            result["status"] = "timeout"
        return result


class _Lane:
    """每个插件一个 FIFO，按插件轮转。已投递但未消费的回调也占用额度。"""

    def __init__(self, kind, workers, per_plugin, limit, capacity):
        self.kind = kind
        self.workers = workers
        self.per_plugin = per_plugin
        self.limit = limit
        self.capacity = capacity
        self.cv = threading.Condition()
        self.queues = OrderedDict()
        self.outstanding = {}
        self.active = {}
        self.keys = {}
        self.threads = 0
        self.pool = None
        self.serial = 0

    def reserve(self, job):
        with self.cv:
            previous = self.keys.get(job.key) if job.key else None
            # 已排队和待交付的旧请求可原位让出名额，运行中的任务必须继续计费。
            replaceable = previous is not None and (
                previous in self.queues.get(job.plugin, ()) or previous.delivery is not None
            )
            count = sum(j.plugin == job.plugin for j in self.outstanding)
            if len(self.outstanding) - replaceable >= self.capacity or count - replaceable >= job.limit:
                metrics.record(job.plugin, self.kind, 0, "rejected")
                raise RuntimeError(f"{self.kind} 任务过多，请等待已有任务完成")
            self.outstanding[job] = None
            if job.key:
                self.keys[job.key] = job
        if previous is not None:
            previous.task.cancel()

    def enqueue(self, job):
        with self.cv:
            if job not in self.outstanding:
                return
            self.queues.setdefault(job.plugin, deque()).append(job)
            if self.pool is None:
                self.pool = ThreadPoolExecutor(self.workers, thread_name_prefix=self.kind)
            if self.threads < self.workers and self.threads < len(self.outstanding):
                self.threads += 1
                try:
                    self.pool.submit(self._serve)
                except BaseException:
                    self.threads -= 1
                    raise
            self.cv.notify()

    def forget(self, job):
        with self.cv:
            self.outstanding.pop(job, None)
            if job.key and self.keys.get(job.key) is job:
                self.keys.pop(job.key)
            queue = self.queues.get(job.plugin)
            if queue and job in queue:
                queue.remove(job)
                if not queue:
                    self.queues.pop(job.plugin)

    def _take(self):
        for name, queue in self.queues.items():
            n = self.active.get(name, 0)
            if n < queue[0].concurrency:
                self.active[name] = n + 1
                job = queue.popleft()
                if queue:
                    self.queues.move_to_end(name)
                else:
                    self.queues.pop(name)
                return job
        return None

    def _serve(self):
        worker = _Interpreter() if self.kind == "task.compute" else None
        try:
            while True:
                with self.cv:
                    job = self._take()
                    if job is None and worker and worker.instance is not None:
                        # 等待下一次同实例计算。宿主停止时可提前唤醒。
                        epoch = self.serial
                        self.cv.wait_for(lambda: self.queues or self.serial != epoch, timeout=1.5)
                        job = self._take()
                    if job is None:
                        self.threads -= 1
                        return
                try:
                    job.execute(worker)
                except BaseException:
                    logger.exception("[Capability] 任务调度失败")
                    job.task.cancel()
                finally:
                    with self.cv:
                        self.active[job.plugin] -= 1
                        if not self.active[job.plugin]:
                            self.active.pop(job.plugin)
                        self.cv.notify()
                    del job
        finally:
            if worker:
                worker.close()

    def snapshot(self, plugin):
        limits = _limits(plugin)
        with self.cv:
            return {
                "kind": self.kind,
                "backend": "interpreter"
                if self.kind == "task.compute" and not getattr(sys, "frozen", False)
                else "thread",
                "active": sum(n for k, n in self.active.items() if not plugin or plugin == k),
                "queued": sum(len(q) for k, q in self.queues.items() if not plugin or plugin == k),
                "outstanding": sum(not plugin or j.plugin == plugin for j in self.outstanding),
                "workers": self.threads,
                "limit": _cap(limits, "max_outstanding", self.limit),
                "concurrency": _cap(limits, "max_concurrency", self.per_plugin),
                "capacity": self.capacity,
            }


_background = _Lane("task.background", 4, 3, 64, 256)
_compute = _Lane("task.compute", 2, 1, 8, 24)


def snapshot(plugin=""):
    return [lane.snapshot(plugin) for lane in (_background, _compute)]


def shutdown_tasks():
    """宿主退出时停发结果、请求协作取消，绝不阻塞 UI 等待用户代码。"""
    for lane in (_background, _compute):
        with lane.cv:
            tasks = [job.task for job in lane.outstanding]
        for task in tasks:
            task.cancel()
    release_idle()


def release_idle():
    with _compute.cv:
        _compute.serial += 1
        _compute.cv.notify_all()


class _CallbackQueue:
    """只在 Qt 主线程操作。相邻投递共享时间预算，避免一批结果占满一次事件循环。"""

    def __init__(self):
        self.pending = deque()
        self.spent = self.last = 0
        self.scheduled = False

    def accept(self, target):
        if threading.current_thread() is not threading.main_thread():
            # 非 Qt 宿主可提供同步投递器。
            if (job := target()) is not None:
                job.deliver()
            return
        if not self.scheduled and time.perf_counter_ns() - self.last > 1_000_000:
            self.spent = 0
        self.pending.append(target)
        if not self.scheduled:
            self._drain()

    def _resume(self):
        self.spent = 0
        self._drain()

    def _drain(self):
        self.scheduled = True
        try:
            while self.pending:
                if self.spent >= 4_000_000:
                    from PyQt5.QtCore import QCoreApplication, QTimer

                    if QCoreApplication.instance() is not None:
                        QTimer.singleShot(0, self._resume)
                        return
                target = self.pending.popleft()
                if (job := target()) is not None:
                    start = time.perf_counter_ns()
                    job.deliver()
                    self.last = time.perf_counter_ns()
                    self.spent += self.last - start
        finally:
            if not self.pending:
                self.scheduled = False


_callbacks = _CallbackQueue()


class _Job:
    def __init__(self, ctx, scope, lane, fn, payload, name, done, error, timeout, key, post):
        self.scope = scope
        self.registry = getattr(ctx, "registry", None)
        self.plugin = ctx.plugin
        self.owner = (ctx.plugin, getattr(scope, "generation", 0))
        limits = _limits(ctx.plugin)
        self.limit = _cap(limits, "max_outstanding", lane.limit)
        self.concurrency = _cap(limits, "max_concurrency", lane.per_plugin)
        self.packet_limit = _cap(limits, "max_compute_bytes", _MAX_PACKET)
        if payload is not None and len(payload) > self.packet_limit:
            raise ValueError("task.compute 输入超过清单字节预算")
        if type(limits.get("timeout_ms")) is int and limits["timeout_ms"] > 0:
            deadline = min(limits["timeout_ms"], 86_400_000) / 1000
            timeout = min(timeout, deadline) if timeout else deadline
        self.task = Task(ctx.plugin, name, self.owner[1], timeout)
        self.lane = lane
        self.key = (self.owner, key) if key else None
        self.fn: Any = fn
        self.payload = payload
        self.done, self.error, self.post = done, error, post
        self.check = getattr(ctx, "check_access", None)
        self.release = None
        self._lock = threading.Lock()
        self.finished = False
        self.queued_at = time.perf_counter_ns()
        self.delivery = None

    def stopped(self):
        if self.task.cancelled() or (self.scope is not None and self.scope.closed):
            return True
        if self.check:
            try:
                self.check()
            except PermissionError:
                return True
        return False

    def start(self, ctx):
        if self.scope is not None and self.scope.closed:
            raise RuntimeError(f"插件 {self.plugin} 已卸载，不能继续启动任务")
        if self.check:
            self.check()
        self.task._stop = self.cancel
        try:
            if self.scope is not None:
                with ctx.registry._lock:
                    if self.check:
                        self.release = BoundResource(ctx, self.lane.kind, self.cancel).close
                    else:
                        self.release = self.scope.on_dispose(self.cancel)
                    self.lane.reserve(self)
                    if defer_activation(self):
                        return self.task
            else:
                self.lane.reserve(self)
            self._activate()
            return self.task
        except BaseException:
            self.cancel()
            raise

    def _activate(self):
        if self.stopped():
            self.cancel()
            return
        try:
            self.lane.enqueue(self)
        except BaseException:
            self.cancel()
            raise

    def cancel(self):
        with self._lock:
            if self.finished:
                return
            self.task._cancel.set()
            running = self.task._future.running() and self.delivery is None
            self.done = self.error = None
            self.task._state["status"] = "timeout" if self.task.expired() else "cancelled"
        if not running:
            self.task._future.cancel()
            self.finish()

    def finish(self):
        with self._lock:
            if self.finished:
                return
            self.finished = True
            self.task._stop = None
            self.fn = self.payload = self.delivery = self.done = self.error = None
            release, self.release = self.release, None
        if self.task.expired():
            self.task._cancel.set()
            self.task._state["status"] = "timeout"
        self.task._deadline = None
        self.lane.forget(self)
        if self.scope is not None and self.scope.pending_setups is not None and self.registry is not None:
            with self.registry._lock:
                if (pending := self.scope.pending_setups) is not None:
                    pending.pop(self._activate, None)
        if release:
            release()

    def execute(self, worker):
        if not self.task._future.set_running_or_notify_cancel():
            return
        start = time.perf_counter_ns()
        metrics.record(self.plugin, self.lane.kind + ".wait", start - self.queued_at)
        try:
            if self.stopped():
                return
            try:
                value = worker.execute(self) if worker else self.fn(self.task)
            except BaseException as exc:
                if self.stopped():
                    return
                try:
                    message = str(exc)[:512]
                except BaseException:
                    message = type(exc).__name__
                self.task._state.update(status="error", error=message)
                callback, value = self.error, BaseException.with_traceback(exc, None)
            else:
                self.task._state["status"] = "done"
                callback = self.done
            if callable(callback) and not self.stopped():
                self.delivery = (callback, value)
                # Qt 队列可能长时间不消费。卸载后连任务本身及其权限检查闭包也不能被队列保活。
                target = ref(self)

                def receive():
                    if target() is not None:
                        _callbacks.accept(target)

                try:
                    posted = self.post(receive)
                except Exception, SystemExit:
                    logger.exception("[Capability] {} 主线程投递失败", self.plugin)
                    posted = False
                if posted is False:
                    self.delivery = None
                    self.task._state.update(status="error", error="主线程投递失败")
        finally:
            if self.stopped():
                self.task._state["status"] = "timeout" if self.task.expired() else "cancelled"
                self.delivery = None
            metrics.record(self.plugin, self.lane.kind, time.perf_counter_ns() - start, self.task._state["status"])
            self.fn = self.payload = self.done = self.error = None
            if self.delivery is None:
                self.finish()
            self.task._future.set_result(None)

    def deliver(self):
        item = self.delivery
        try:
            if self.task.expired():
                self.task._state["status"] = "timeout"
                metrics.record(self.plugin, "callback", 0, "timeout")
            if item and not self.stopped():
                callback, value = item
                t0 = time.perf_counter_ns()
                try:
                    callback(value)
                except Exception, SystemExit:
                    logger.exception("[Capability] {} 后台回调失败", self.plugin)
                    metrics.record(self.plugin, "callback", time.perf_counter_ns() - t0, "error")
                else:
                    metrics.record(self.plugin, "callback", time.perf_counter_ns() - t0)
        finally:
            self.finish()


def runner(ctx: Any, post, *, compute=False):
    """后台 I/O 和 CPU 使用同一任务协议。计算只传函数代码和字节串，禁止捕获宿主对象。"""
    scope = getattr(ctx, "scope", None)
    if scope is None and getattr(ctx, "registry", None) is not None and ctx.plugin:
        scope = ctx.registry.scope_for(ctx.plugin, ctx.surface)

    def dispatch(fn, payload, name, on_done, on_error, timeout, key):
        if timeout is not None and (not math.isfinite(timeout) or timeout <= 0):
            raise ValueError("timeout 必须是正秒数")
        if not isinstance(key, str) or len(key) > 128:
            raise ValueError("key 必须是不超过 128 字符的字符串")
        lane = _compute if compute else _background
        return _Job(ctx, scope, lane, fn, payload, name, on_done, on_error, timeout, key, post).start(ctx)

    def background(fn, name="", on_done=None, on_error=None, *, timeout=None, key=""):
        if not callable(fn):
            return None
        return dispatch(fn, None, name, on_done, on_error, timeout, key)

    def calculate(fn, payload, name="", on_done=None, on_error=None, *, timeout=30.0, key=""):
        if type(payload) is not bytes or len(payload) > _MAX_PACKET:
            raise ValueError("task.compute 输入必须是最多 4 MiB 的 bytes")
        if (
            not inspect.isfunction(fn)
            or fn.__closure__
            or fn.__defaults__
            or fn.__kwdefaults__
            or fn.__code__.co_flags & (inspect.CO_COROUTINE | inspect.CO_GENERATOR | inspect.CO_ASYNC_GENERATOR)
        ):
            raise TypeError("task.compute 需要无闭包、无默认参数的同步 Python 函数")
        inspect.signature(fn).bind(payload)
        code = marshal.dumps(fn.__code__)
        if len(code) > _MAX_PACKET:
            raise ValueError("task.compute 函数超过字节预算")
        return dispatch(code, payload, name, on_done, on_error, timeout, key)

    return calculate if compute else background
