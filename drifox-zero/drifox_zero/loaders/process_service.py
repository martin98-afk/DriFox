"""独立服务的双进程换代。磁盘、启动、迁移、探测、调用及回收均不占用界面线程。"""

from __future__ import annotations

import logging
import tempfile
import threading
import time
from pathlib import Path

from .. import turns
from ._source_file import read_source

logger = logging.getLogger(__name__)


class ServiceError(RuntimeError):
    """单次调用被插件拒绝，通信仍然正常。"""


def snapshot_files(root, component="services"):
    """管理器比对与进程试载使用相同的目录边界、文件顺序和读取上限。"""
    services = root / component
    if services.is_symlink() or root.is_symlink():
        raise PermissionError("服务目录不允许链接")
    # 开发环境的插件根可能是相对路径。仅在边界比较时统一解析，保留原路径供快照复制。
    boundary = services.resolve()
    files = []
    remaining = 256 * 1024 * 1024
    for index, file in enumerate(services.rglob("*")):
        if index >= 8192:
            raise ValueError("独立服务文件过多")
        if file.is_symlink() or not file.resolve().is_relative_to(boundary):
            raise PermissionError("服务文件不允许链接")
        relative = file.relative_to(root)
        if file.is_dir() or "__pycache__" in relative.parts or file.suffix in {".pyc", ".pyo"}:
            continue
        files.append(file)
    for file in sorted(files):
        data = read_source(file, remaining + 1)
        remaining -= len(data)
        if remaining < 0:
            raise ValueError("独立服务超过 256 MiB")
        yield file, data


def _copy(root, target, component):
    for file, data in snapshot_files(root, component):
        output = target / file.relative_to(root)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(data)


class _Worker:
    def __init__(self, path, ids, timeout, *, entry=None, component="services"):
        import multiprocessing
        import socket

        from ._service_worker import serve

        self.generation = 0
        self.timeout = timeout
        self.temp = tempfile.TemporaryDirectory(prefix="drifox-service-")
        self.channel, child = socket.socketpair()
        self.process = multiprocessing.get_context("spawn").Process(
            target=entry or serve, args=(child, self.temp.name, ids), daemon=True, name=f"{component}-{path.name}"
        )
        try:
            _copy(path, Path(self.temp.name), component)
            self.process.start()
            child.close()
            self._receive(time.monotonic() + timeout)
        except BaseException:
            child.close()
            self.close()
            raise

    def _receive(self, deadline):
        from ._service_worker import receive

        response = receive(self.channel, deadline)
        if not isinstance(response, list) or len(response) != 2 or type(response[0]) is not bool:
            raise ValueError("无效的独立服务响应")
        if not response[0]:
            raise ServiceError(str(response[1])[:80])
        return response[1]

    def request(self, data):
        deadline = time.monotonic() + self.timeout
        self.channel.settimeout(self.timeout)
        self.channel.sendall(data)
        return self._receive(deadline)

    def call(self, operation, *args):
        from ._service_worker import encode

        return self.request(encode([operation, args, {}]))

    def close(self):
        try:
            self._shutdown()
        except OSError, ValueError:
            logger.warning("独立服务进程清理失败", exc_info=True)

    def _shutdown(self):
        self.channel.close()
        if self.process.pid is not None:
            self.process.join(0.1)
            if self.process.is_alive():
                self.process.kill()
                self.process.join(2)
        # join 已从活动子进程集合摘除。解释器退出时 multiprocessing 仍可能持有
        # 该对象的快照，不提前 close 使其后续 join 失效。句柄随最后一个引用释放。
        self.temp.cleanup()


class Supervisor:
    """稳定代理持有最近一次通过探测的进程。正在运行的调用结束后才允许切换。"""

    def __init__(self, plugin):
        spec = plugin.manifest["service_process"]
        if not isinstance(spec, dict) or set(spec) - {"actions", "timeout_ms", "health_interval_ms"}:
            raise ValueError("service_process 格式错误")
        actions = spec.get("actions")
        if (
            not isinstance(actions, list)
            or not actions
            or len(actions) > 128
            or not all(isinstance(item, str) and item.isidentifier() for item in actions)
            or len(set(actions)) != len(actions)
        ):
            raise ValueError("独立服务需要唯一操作名")
        timeout = spec.get("timeout_ms", 5000)
        if type(timeout) is not int or not 100 <= timeout <= 60000:
            raise ValueError("独立服务超时必须在 100 到 60000 毫秒之间")
        interval = spec.get("health_interval_ms", 0)
        if type(interval) is not int or (interval and not 250 <= interval <= 60000):
            raise ValueError("周期健康检查间隔必须在 250 到 60000 毫秒之间")
        self.interval = interval / 1000
        self._stop = threading.Event()
        self.timeout = timeout / 1000
        self.path = plugin.path
        from copy import deepcopy

        self.manifest = deepcopy(plugin.manifest)
        self.ids = tuple(f"service.{plugin.name}:{name}" for name in actions)
        self._state = threading.Lock()
        self._calls = threading.Lock()
        self._slots = threading.BoundedSemaphore(4)
        self._ready = threading.Event()
        self._closed = False
        self._runtime = getattr(plugin, "runtime", None)
        self._requested = self._completed = self._generation = 0
        self._error = ""
        self._current = self._previous = None
        self._stateful = False
        self._published = False
        self._retained = set()
        self._versioned = True

    def snapshot(self):
        with self._state:
            return dict(
                generation=self._generation,
                pending=self._completed < self._requested,
                ready=not self._closed and self._published,
                error=self._error,
            )

    def reload(self):
        if observer := getattr(self._runtime, "observe_process", None):
            observer(self)
        with self._state:
            if self._closed:
                raise RuntimeError("服务已关闭")
            start = self._requested == self._completed
            if self._requested == 0 and self.interval:
                threading.Thread(target=self._monitor, name="service-health", daemon=True).start()
            self._requested += 1
            if start:
                if self._current is None:
                    self._ready.clear()
                threading.Thread(target=self._prepare, name="service-prepare", daemon=True).start()

    def _start_worker(self):
        return _Worker(self.path, self.ids, self.timeout)

    def _prepare(self):
        while True:
            with self._state:
                ticket = self._requested
                if self._closed:
                    return
            candidate = retired = None
            error = ""
            try:
                candidate = self._start_worker()
                with self._calls:
                    with self._state:
                        if self._closed:
                            return
                        if ticket != self._requested:
                            continue
                    old = self._current
                    if old is not None and not old.process.is_alive():
                        retired, old = old, None
                        self._current = None
                        with self._state:
                            self._published = False
                        retired.close()
                        retired = None
                    state = old.call("dump") if old else None
                    if state is not None:
                        candidate.call("restore", *state)
                    # 切换后探测，期间其它调用在锁外等待。上一个进程尚未退役。
                    self._current = candidate
                    try:
                        candidate.call("health")
                        with self._state:
                            if self._closed or ticket != self._requested:
                                self._current = old
                            else:
                                if self._versioned and old is not None and state is None:
                                    turns.remember(self, old)
                                retired, self._previous = self._previous, old
                                self._generation = ticket
                                self._current.generation = ticket
                                self._published = True
                                self._stateful = state is not None
                                candidate = None
                    except BaseException:
                        self._current = old
                        raise
            except Exception as exc:
                error = type(exc).__name__
                logger.warning("独立服务 %s 换代失败 %s", self.path.name, error)
            finally:
                if candidate:
                    candidate.close()
                if retired:
                    self._retire(retired)
            with self._state:
                self._error = error
                self._completed = ticket
                if self._requested == ticket or self._closed:
                    self._ready.set()
                    return

    def _retire(self, worker):
        if not self._versioned or not turns.has_sessions():
            worker.close()
            return
        with self._state:
            self._retained.add(worker)
        turns.retire_when_unused(self, lambda item: item is worker, self._release, worker)

    def _release(self, worker):
        with self._state:
            if worker not in self._retained:
                return
            self._retained.remove(worker)
        threading.Thread(target=worker.close, name="service-release", daemon=False).start()

    def _failover(self, exc):
        with self._state:
            retired, self._current, self._previous = self._current, self._previous, None
            self._error = type(exc).__name__
            self._generation = getattr(self._current, "generation", 0)
            self._published = self._current is not None
            return retired

    def _monitor(self):
        while not self._stop.wait(self.interval):
            if not self._calls.acquire(False):
                continue
            retired = None
            try:
                if self._current is not None and not self._closed:
                    self._current.call("health")
            except Exception as exc:
                retired = self._failover(exc)
            finally:
                self._calls.release()
            if retired is not None:
                retired.close()

    def action(self, cid):
        async def invoke(*args, **kwargs):
            import asyncio

            if not self._slots.acquire(False):
                raise ServiceError("独立服务正在处理过多请求")
            # 取消调用方的 await 无法撤回已发送的业务操作。名额随真实工作结束释放。
            task = asyncio.create_task(asyncio.to_thread(self._invoke, cid, args, kwargs))

            def done(future):
                self._slots.release()
                if not future.cancelled():
                    future.exception()

            task.add_done_callback(done)
            return await asyncio.shield(task)

        return invoke

    def _invoke(self, cid, args, kwargs, *, generation=None):
        from ._service_worker import encode

        data = encode([cid, args, kwargs])
        if not self._ready.wait(self.timeout * 2):
            raise TimeoutError("独立服务尚未启动")
        retired = None
        try:
            with self._calls:
                worker = turns.resolve(self, self._current) if self._versioned else self._current
                if self._closed or worker is None:
                    raise ServiceError("独立服务不可用")
                if generation is not None and generation != worker.generation:
                    raise ServiceError("目标进程已换代，丢弃上一版输入")
                try:
                    value = worker.request(data)
                except ServiceError:
                    raise
                except Exception as exc:
                    # 崩溃或超时无法确认外部副作用。绝不重放失败的请求。
                    if worker is self._current:
                        retired = self._failover(exc)
                    elif worker is self._previous:
                        retired, self._previous = worker, None
                    raise ServiceError("独立服务中断，未重放请求") from exc
                if self._stateful and worker is self._current:
                    # 已成功写入的新版状态不能回退至迁移前的旧快照。
                    retired, self._previous = self._previous, None
                return value
        finally:
            if retired:
                retired.close()

    def close(self):
        with self._state:
            if self._closed:
                return
            self._closed = True
            self._stop.set()
            self._ready.set()
        # 不阻塞 Qt。进程退出前先收完已发布代，再交由 multiprocessing 清理其它子进程。
        threading.Thread(target=self._dispose, name="service-retire", daemon=False).start()

    def _dispose(self):
        with self._calls:
            turns.invalidate(self)
            with self._state:
                workers = (self._current, self._previous, *self._retained)
                self._retained.clear()
            self._current = self._previous = None
        for worker in workers:
            if worker:
                worker.close()


def stage(plugin, pool, scope):
    worker = scope.worker = Supervisor(plugin)
    pool.provide_many({cid: worker.action(cid) for cid in worker.ids})
    pool.on_dispose(worker.close)
    pool.activate(worker.reload)
