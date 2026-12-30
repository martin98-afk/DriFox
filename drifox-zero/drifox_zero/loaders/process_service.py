"""独立服务的双进程换代。磁盘、启动、迁移、探测、调用及回收均不占用界面线程。"""

from __future__ import annotations

import logging
import tempfile
import threading
import time
from contextlib import contextmanager
from contextvars import copy_context
from functools import partial
from pathlib import Path

from .. import turns
from ._service_image import ServiceImage
from ._source_file import read_source

logger = logging.getLogger(__name__)


class ServiceError(RuntimeError):
    """单次调用被插件拒绝，通信仍然正常。"""


def snapshot_files(root, component="services", *, private=False):
    """管理器比对与进程试载使用相同的目录边界、文件顺序和读取上限。"""
    services = root / component
    if services.is_symlink() or root.is_symlink():
        raise PermissionError("服务目录不允许链接")
    # 开发环境的插件根可能是相对路径。仅在边界比较时统一解析，保留原路径供快照复制。
    boundary = services.resolve()
    if private and (
        root.is_junction() or services.is_junction() or boundary != root.parent.resolve() / root.name / component
    ):
        raise PermissionError("隔离服务目录不能重定向")
    files = []
    remaining = 256 * 1024 * 1024
    for index, file in enumerate(services.rglob("*")):
        if index >= 8192:
            raise ValueError("独立服务文件过多")
        if file.is_symlink() or (private and file.is_junction()) or not file.resolve().is_relative_to(boundary):
            raise PermissionError("服务文件不允许链接")
        relative = file.relative_to(root)
        if file.is_dir() or "__pycache__" in relative.parts or file.suffix in {".pyc", ".pyo"}:
            continue
        files.append(file)
    for file in sorted(files):
        if private:
            # 从已核对的边界重新构造路径，防止遍历后父目录被替换为链接。
            source = boundary / file.relative_to(services)
            data = read_source(source, remaining + 1, confined=True, private=True)
        else:
            data = read_source(file, remaining + 1)
        remaining -= len(data)
        if remaining < 0:
            raise ValueError("独立服务超过 256 MiB")
        yield file, data


def _copy(root, target, component, *, private=False, revisions=None):
    for file, data in snapshot_files(root, component, private=private):
        output = target / file.relative_to(root)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(data)
        if revisions is not None:
            from ._service_code import revision

            revisions[file.relative_to(root)] = revision(data)


class _Worker:
    def __init__(self, path, ids, timeout, *, entry=None, component="services", wasi_root=None, wasi_lifetime=None):
        import multiprocessing
        import socket

        from ._service_worker import serve

        self.generation = 0
        self.timeout = timeout
        self.temp = tempfile.TemporaryDirectory(prefix="drifox-service-")
        self.channel, child = socket.socketpair()
        if wasi_root is not None:
            from ._wasi_process import WasiProcess

            self.process = WasiProcess(child, self.temp.name, ids, wasi_root, lifetime=wasi_lifetime)
        else:
            self.process = multiprocessing.get_context("spawn").Process(
                target=entry or serve, args=(child, self.temp.name, ids), daemon=True, name=f"{component}-{path.name}"
            )
        try:
            _copy(path, Path(self.temp.name), component, private=wasi_root is not None)
            self.process.start()
            if wasi_root is None:
                child.close()
            self.stateful = self._receive(time.monotonic() + timeout) is True
        except BaseException:
            child.close()
            self.close()
            raise

    def is_alive(self):
        return self.process.is_alive()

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


def _close_worker(worker):
    try:
        worker.close()
    except Exception:
        logger.warning("独立服务进程或快照回收失败", exc_info=True)


class Supervisor:
    """稳定代理持有最近一次通过探测的进程。正在运行的调用结束后才允许切换。"""

    def __init__(self, plugin):
        spec = plugin.manifest["service_process"]
        keys = {
            "actions",
            "stdio",
            "timeout_ms",
            "health_interval_ms",
            "lazy",
            "idle_timeout_ms",
            "restart_limit",
            "sandbox",
            "max_pending",
        }
        if not isinstance(spec, dict) or set(spec) - keys:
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
        idle = spec.get("idle_timeout_ms", 0)
        if type(idle) is not int or (idle and not 250 <= idle <= 86_400_000):
            raise ValueError("空闲回收间隔必须在 250 到 86400000 毫秒之间")
        self.idle = idle / 1000
        self.lazy = spec.get("lazy", False)
        if type(self.lazy) is not bool:
            raise ValueError("service_process.lazy 必须是布尔值")
        self.restart_limit = spec.get("restart_limit", 0)
        if type(self.restart_limit) is not int or not 0 <= self.restart_limit <= 10:
            raise ValueError("每分钟允许重启 0 到 10 次")
        self.sandbox = spec.get("sandbox", "")
        self._wasi_root = None
        self._wasi_lifetime = None
        if self.sandbox not in ("", "scoped", "wasi"):
            raise ValueError("未知的独立服务权限模式")
        if self.sandbox == "wasi":
            from ._wasi_process import WasiLifetime, runtime_root

            self._wasi_root = runtime_root()
            self._wasi_lifetime = WasiLifetime()
        elif self.sandbox == "scoped":
            import sys

            if sys.platform != "darwin" or getattr(sys, "frozen", False):
                raise PermissionError("当前系统不支持 scoped 服务，拒绝无隔离运行")
        self.stdio = None
        self._stdio_lifetime = None
        if "stdio" in spec:
            from ._stdio_service import StdioLifetime, StdioSpec

            if "sandbox" in spec:
                raise PermissionError("外部运行时不能声明 Python 沙箱")
            self.stdio = StdioSpec.parse(spec["stdio"], runtimes=getattr(plugin, "_runtimes", None))
            self._stdio_lifetime = StdioLifetime()
        self._images = bool(self.lazy or idle or self.restart_limit or self.sandbox or self.stdio)
        self._watching = False
        self.interval = interval / 1000
        self._stop = threading.Event()
        self.timeout = timeout / 1000
        self.path = plugin.path
        from copy import deepcopy

        self.manifest = deepcopy(plugin.manifest)
        self.ids = tuple(f"service.{plugin.name}:{name}" for name in actions)
        self._state = threading.Lock()
        self._calls = threading.Lock()
        limit = spec.get("max_pending", 4)
        if type(limit) is not int or not 1 <= limit <= 4:
            raise ValueError("独立服务同时接纳的请求数必须在 1 到 4 之间")
        self._slots = threading.BoundedSemaphore(limit)
        self._ready = threading.Event()
        self._settled = threading.Event()
        self._closed = False
        self._runtime = getattr(plugin, "runtime", None)
        self._requested = self._completed = self._generation = self._cancelled_ticket = 0
        self._error = ""
        self._current = self._previous = None
        self._stateful = False
        self._published = False
        self._retained = set()
        self._versioned = True

    def snapshot(self):
        with self._state:
            info = {}
            if self._images:
                image = self._current
                assert image is None or isinstance(image, ServiceImage)
                info = dict(
                    dormant=image is not None and image.active is None,
                    starts=image.starts if image else 0,
                    sleeps=image.sleeps if image else 0,
                    sandbox=self.sandbox or "none",
                )
            if self.stdio:
                info["runtime"] = self.stdio.runtime
            return dict(
                **info,
                generation=self._generation,
                pending=self._completed < self._requested,
                ready=not self._closed and self._published,
                error=self._error,
            )

    def reload(self, plugin=None):
        # 同步入口还会交给 pool.activate，返回值只能是清理函数或 None。
        if self.stdio is None or plugin is None:
            self.request_reload()
            return

        def validate():
            if getattr(plugin, "_manifest_revision", None):
                if not plugin.manifest_matches_disk():
                    raise RuntimeError("试载期间跨语言服务清单已改变")
            elif digest := getattr(plugin, "_manifest_digest", None):
                import hashlib

                from ._source_file import read_manifest_bytes

                raw = read_manifest_bytes(self.path / ".drifox-plugin/plugin.json")
                if hashlib.blake2b(raw, digest_size=16).digest() != digest:
                    raise RuntimeError("试载期间跨语言服务清单已改变")

        self.request_reload(validate=validate)

    def request_reload(self, *, validate=None):
        if observer := getattr(self._runtime, "observe_process", None):
            observer(self)
        with self._state:
            if self._closed:
                raise RuntimeError("服务已关闭")
            start = self._requested == self._completed
            if self._requested == 0 and self.interval and not self._images:
                threading.Thread(target=self._monitor, name="service-health", daemon=True).start()
            self._settled.clear()
            self._requested += 1
            self._validate = validate
            if start:
                if self._current is None:
                    self._ready.clear()
                self._preparer = threading.Thread(target=self._prepare, name="service-prepare", daemon=True)
                self._preparer.start()
            return self._requested

    def cancel_reload(self, ticket):
        # 与最终发布共用同一把锁，取消较早的请求不会误伤下一次保存。
        with self._state:
            if self._requested == ticket and self._generation < ticket:
                self._cancelled_ticket = ticket

    def _start_worker(self):
        if self._images:
            return ServiceImage(
                self.path,
                self.ids,
                self.timeout,
                self.sandbox,
                wasi_root=self._wasi_root,
                wasi_lifetime=self._wasi_lifetime,
                stdio=self.stdio,
                stdio_lifetime=self._stdio_lifetime,
            )
        return _Worker(self.path, self.ids, self.timeout)

    @contextmanager
    def _publish_lock(self, candidate):
        if self.stdio is None:
            with self._calls:
                yield
            return
        assert isinstance(candidate, ServiceImage)
        # 通常在锁外完成磁盘检查。等待旧版调用结束时可能又保存或撤权，需重新核对。
        candidate.verify_stdio(self.path)
        waiting = not self._calls.acquire(blocking=False)
        if waiting:
            self._calls.acquire()
        try:
            if waiting:
                candidate.verify_stdio(self.path)
            # 仅保留宿主可能绑定的模块版本，供单代 Node 会话核对实际发布的源码。
            modules = self.manifest.get("node_local")
            if isinstance(modules, dict) and candidate.revisions:
                names = {name for name in modules.values() if isinstance(name, str)}
                candidate.revisions = {
                    p: v for p, v in candidate.revisions.items() if p.name in names and len(p.parts) == 2
                }
            else:
                candidate.revisions = None
            yield
        finally:
            self._calls.release()

    def _prepare(self):
        while True:
            with self._state:
                ticket = self._requested
                validate = self._validate
                if self._closed:
                    return
            candidate = retired = None
            error = ""
            try:
                candidate = self._start_worker()
                # 首次只保留代码快照。热更新仍试载候选，不持有调用锁等待子进程启动。
                cold = self.lazy and ticket == 1
                if self.stdio is not None and validate is not None:
                    validate()
                if isinstance(candidate, ServiceImage) and not cold:
                    candidate.wake(probe=False)
                # 无状态的外部服务先完成握手与磁盘复核，旧进程仍可接单。
                if self.stdio is not None and not cold:
                    candidate.call("health")
                with self._publish_lock(candidate):
                    with self._state:
                        if self._closed:
                            return
                        if ticket != self._requested:
                            continue
                        if ticket == self._cancelled_ticket:
                            raise ServiceError("独立服务换代已取消")
                    old = self._current
                    if old is not None and not (
                        old.available() if isinstance(old, ServiceImage) else old.process.is_alive()
                    ):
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
                        if not cold and self.stdio is None:
                            candidate.call("health")
                        if self.lazy and isinstance(old, ServiceImage) and old.active is None:
                            assert isinstance(candidate, ServiceImage)
                            candidate.sleep()
                        if validate is not None:
                            validate()
                        with self._state:
                            if self._closed or ticket != self._requested or ticket == self._cancelled_ticket:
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
                        if isinstance(self._current, ServiceImage) and self._current.active is not None:
                            self._watch_images()
                    except BaseException:
                        self._current = old
                        raise
            except Exception as exc:
                error = type(exc).__name__
                logger.warning("独立服务 %s 换代失败 %s", self.path.name, error)
            finally:
                # 单个快照清理失败也要结算本轮，不能令后续保存永久等待。
                if candidate is not None:
                    _close_worker(candidate)
                if retired is not None:
                    self._retire(retired)
            with self._state:
                self._error = error
                self._completed = ticket
                if self._requested == ticket or self._closed:
                    self._validate = None
                    self._settled.set()
                    self._ready.set()
                    return

    def _retire(self, worker):
        if not self._versioned or not turns.has_sessions():
            _close_worker(worker)
            return
        with self._state:
            self._retained.add(worker)
        turns.retire_when_unused(self, lambda item: item is worker, self._release, worker)

    def _release(self, worker):
        with self._state:
            if worker not in self._retained:
                return
            self._retained.remove(worker)

        def release():
            if self._images:
                # 确保监控线程已完成在本代上的最后一次状态导出。
                with self._calls:
                    pass
            worker.close()

        threading.Thread(target=release, name="service-release", daemon=False).start()

    def _failover(self, exc):
        with self._state:
            retired, self._current, self._previous = self._current, self._previous, None
            self._error = type(exc).__name__
            self._generation = getattr(self._current, "generation", 0)
            self._published = self._current is not None
            return retired

    def _watch_images(self):
        # 调用方持有 _calls，避免初次唤醒与最后一个进程休眠同时发生。
        if self._watching or not (self.idle or self.interval):
            return
        self._watching = True
        threading.Thread(target=self._monitor_images, name="service-lifecycle", daemon=True).start()

    def _monitor_images(self):
        period = min(value for value in (self.idle, self.interval) if value)
        next_probe = time.monotonic() + self.interval
        while not self._stop.wait(period):
            with self._calls:
                if self._closed:
                    return
                with self._state:
                    images = [self._current, self._previous, *self._retained]
                now = time.monotonic()
                probe = self.interval and now >= next_probe
                if probe:
                    next_probe = now + self.interval
                for image in images:
                    if image is None or image.active is None:
                        continue
                    sleeping = self.idle and now - image.last_used >= self.idle
                    try:
                        if sleeping:
                            image.sleep()
                        elif probe and image is self._current:
                            image.call("health")
                    except Exception as exc:
                        # 无法导出状态时保留仍在工作的进程，绝不因回收而丢失状态。
                        if image is self._current and not (
                            sleeping and isinstance(exc, ServiceError) and image.available()
                        ):
                            self._interrupt(image, exc)
                        else:
                            logger.warning("独立服务无法休眠 %s", type(exc).__name__)
                if not any(image is not None and image.active is not None for image in images):
                    self._watching = False
                    return

    def _interrupt(self, image, exc):
        if self._closed:
            return
        # 仅显式选择重启的无状态服务在下一次新调用恢复。旧请求永不重放。
        if self._previous is None and not (self._stateful or image.stateful) and image.can_restart(self.restart_limit):
            with self._state:
                self._error = type(exc).__name__
            return
        if retired := self._failover(exc):
            retired.close()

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

    def probe(self):
        """开发工具在非 UI 线程调用。等待候选提交并验证首次冷启动，不执行任何业务操作。"""
        if not self._settled.wait(self.timeout * 3):
            raise TimeoutError("独立服务尚未完成试载")
        with self._calls:
            if self._closed or self._error or self._current is None:
                raise ServiceError(self._error or "服务不可用")
            self._current.call("health")
            if self._images:
                self._watch_images()
            return self.snapshot()

    def action(self, cid):
        async def invoke(*args, **kwargs):
            import asyncio

            if not self._slots.acquire(False):
                raise ServiceError("独立服务正在处理过多请求")
            # 取消调用方的 await 无法撤回已发送的业务操作。名额随真实工作结束释放。
            cancelled = threading.Event()
            try:
                # 直接提交给执行器，保留整条调用链的权限与回合上下文，省去额外的 Task 调度。
                invoke_in_worker = partial(self._invoke, cid, args, kwargs, cancelled=cancelled)
                task = asyncio.get_running_loop().run_in_executor(None, copy_context().run, invoke_in_worker)
            except BaseException:
                self._slots.release()
                raise

            def done(future):
                self._slots.release()
                if not future.cancelled():
                    future.exception()

            task.add_done_callback(done)
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                cancelled.set()
                raise

        return invoke

    def _invoke(self, cid, args, kwargs, *, generation=None, cancelled=None):
        from ..capabilities.pool import check_dispatch
        from ._service_worker import encode

        def authorize():
            if cancelled is not None:
                if cancelled.is_set():
                    raise ServiceError("请求已取消，未发送")
                check_dispatch()

        if self.stdio is not None:
            from ._stdio_service import encode_request

            data = encode_request(cid, args, kwargs)
        else:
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
                # 排队与冷启动期间均可能撤权。拒绝派发不能算作进程故障或消耗重启预算。
                authorize()
                if isinstance(worker, ServiceImage) and worker.active is None:
                    try:
                        worker.wake()
                    except Exception as exc:
                        if worker is self._current:
                            self._interrupt(worker, exc)
                        raise ServiceError("独立服务启动失败，未发送请求") from exc
                    if self._closed:
                        raise ServiceError("服务已关闭")
                    self._watch_images()
                    authorize()
                try:
                    value = worker.request(data)
                    if isinstance(worker, ServiceImage) and worker is self._current and worker.failures:
                        with self._state:
                            if self._generation == self._completed:
                                self._error = ""
                except ServiceError:
                    raise
                except Exception as exc:
                    # 崩溃或超时无法确认外部副作用。绝不重放失败的请求。
                    if worker is self._current:
                        if self._images:
                            self._interrupt(worker, exc)
                        else:
                            retired = self._failover(exc)
                    elif worker is self._previous:
                        retired, self._previous = worker, None
                    raise ServiceError("独立服务中断，未重放请求") from exc
                if self._stateful and worker is self._current:
                    # 已成功写入的新版状态不能回退至迁移前的旧快照。
                    retired, self._previous = self._previous, None
                # 业务操作已执行，先记账再决定是否仍能向原消费者交付结果。
                if cancelled is not None:
                    check_dispatch()
                return value
        finally:
            if retired:
                retired.close()

    def close(self):
        with self._state:
            if self._closed:
                return
            self._closed = True
            self._validate = None
            self._stop.set()
            self._settled.set()
            self._ready.set()
        # 独立管道唤醒忙碌、冷启动中及旧回合占用的客户机，后台线程负责收尾。
        if self._wasi_lifetime is not None:
            self._wasi_lifetime.close()
        if self._stdio_lifetime is not None:
            self._stdio_lifetime.close()
        # 不阻塞 Qt。进程退出前先收完已发布代，再交由 multiprocessing 清理其它子进程。
        self._retiring = threading.Thread(target=self._dispose, name="service-retire", daemon=False)
        self._retiring.start()

    def join(self):
        """异步目录在执行器中等待清理，Qt 同步卸载仍立即返回。"""
        for thread in (getattr(self, "_preparer", None), self._retiring):
            if thread is not None:
                thread.join()

    def _dispose(self):
        with self._calls:
            turns.invalidate(self)
            with self._state:
                workers = (self._current, self._previous, *self._retained)
                self._retained.clear()
            self._current = self._previous = None
        for worker in workers:
            if worker:
                _close_worker(worker)


def stage(plugin, pool, scope, *, runtime=None):
    worker = scope.worker = Supervisor(plugin)
    pool.provide_many({cid: worker.action(cid) for cid in worker.ids})
    if runtime is None:
        pool.on_dispose(worker.close)
        pool.activate((lambda: worker.reload(plugin)) if worker.stdio else worker.reload)
    else:
        scope.async_directory = True
        pool.on_dispose(lambda: runtime.retire_process(worker))
        scope.pending_setups.async_setup = lambda: runtime.reload_process(worker, plugin)
