"""由调用方的 asyncio 循环驱动。同步插件不导入本模块，不创建后台循环。"""

from __future__ import annotations

import asyncio
import inspect
import sys
from typing import Any

from ._darwin_ready import wake_ready
from .context import _UNSET, _changed_keys, _config_snapshot, _names


def standalone_loop() -> asyncio.AbstractEventLoop:
    """供 asyncio.run 的独立宿主选用。保留宿主默认策略，不接管已经运行的事件循环。"""
    if sys.platform != "darwin":
        return asyncio.new_event_loop()

    import selectors

    class AdaptiveSelector(selectors.BaseSelector):
        """小规模 I/O 用标准库 select。超过上限时一次性迁移，避免来回切换。"""

        def __init__(self):
            self.backend: selectors.BaseSelector = selectors.SelectSelector()

        def _promote(self):
            replacement = selectors.DefaultSelector()
            try:
                for key in self.backend.get_map().values():
                    replacement.register(key.fileobj, key.events, key.data)
            except BaseException:
                replacement.close()
                raise
            self.backend.close()
            self.backend = replacement

        def register(self, fileobj, events, data=None):
            if isinstance(self.backend, selectors.SelectSelector) and len(self.backend.get_map()) >= 32:
                self._promote()
            return self.backend.register(fileobj, events, data)

        def unregister(self, fileobj):
            return self.backend.unregister(fileobj)

        def modify(self, fileobj, events, data=None):
            return self.backend.modify(fileobj, events, data)

        def select(self, timeout=None):
            try:
                return self.backend.select(timeout)
            except ValueError, OSError:
                # 少量文件也可能分到超出 select 范围的描述符。保留现有登记和超时。
                if not isinstance(self.backend, selectors.SelectSelector):
                    raise
                self._promote()
                return self.backend.select(timeout)

        def get_map(self):
            return self.backend.get_map()

        def close(self):
            self.backend.close()

    return asyncio.SelectorEventLoop(AdaptiveSelector())


def run(awaitable, *, debug: bool | None = None, loop_factory=None):
    """运行独立宿主并负责关闭循环。显式提供工厂时完全按宿主的选择创建。"""
    factory = standalone_loop if loop_factory is None else loop_factory
    return asyncio.run(awaitable, debug=debug, loop_factory=factory)


class UpdateSupersededError(RuntimeError):
    """更新已被更晚通过验证的配置取代。"""


async def invoke(callback, *args):
    try:
        result = callback(*args)
        if result is None:
            return None
        if inspect.isawaitable(result):
            return await result
        return result
    except SystemExit as exc:
        raise RuntimeError("插件请求退出") from exc


def _schedule(loop, coroutine, *, eager=True):
    # 保留调用者安装的任务工厂及第三方事件循环的调度约定。
    if eager and loop.get_task_factory() is None and isinstance(loop, asyncio.BaseEventLoop):
        options: dict[str, Any] = {"eager_start": True}
        task = loop.create_task(coroutine, **options)
    else:
        task = loop.create_task(coroutine)
    if sys.platform == "darwin" and not task.done():
        wake_ready(loop)
    return task


class _Cleanup:
    """提前释放由作用域托管。取消任一等待者，都不会取消实际清理。"""

    __slots__ = ("owner", "callback", "running", "waiter")

    def __init__(self, owner, callback):
        self.owner = owner
        self.callback = callback
        self.running = False
        self.waiter = None

    async def __call__(self):
        run = self.owner
        if run is None:
            return
        if not self.running:
            # 从逆序栈移入任务表。卸载会等待这些任务，不会强行取消清理器。
            options: dict[str, Any] = {"eager_start": False}
            task = asyncio.create_task(self.drain(), **options)
            self.running = task
            if not run.signal.is_set():
                run.stack.pop(self)
                run.tasks[task] = False
                task.add_done_callback(run._done)
            self.waiter = task
        elif self.running is asyncio.current_task():
            return
        elif self.waiter is None:
            # 卸载正在原地清理时，只有并发等待者才需要额外的 Future。
            self.waiter = asyncio.get_running_loop().create_future()
        if (error := await asyncio.shield(self.waiter)) is not None:
            run.stack.pop(self, None)
            raise error

    async def drain(self):
        self.running = asyncio.current_task()
        try:
            await invoke(self.callback)
        except BaseException as exc:
            # 卸载中提前释放时仍在逆序栈上。等待者若已取消，由卸载方接收失败。
            owner = self.owner
            if owner is not None and self in owner.stack and isinstance(exc, (Exception, asyncio.CancelledError)):
                owner.stack[self] = exc
                return exc
            if self.waiter is not None and self.waiter is not self.running:
                self.waiter.set_exception(exc)
                self.waiter.exception()
            raise
        else:
            if self.waiter is not None and self.waiter is not self.running:
                self.waiter.set_result(None)
        finally:
            self.callback = self.owner = self.running = self.waiter = None


class Execution:
    """一次激活拥有独立的取消信号、任务和异步清理栈。"""

    def __init__(self, ctx):
        self.ctx = ctx
        self.signal = asyncio.Event()
        self.tasks = {}
        self.stack: dict[_Cleanup, BaseException | None] = {}
        self.batch: Any = None
        self.errors = []
        self.dependencies = set()
        self.dependents = set()
        self.finished: asyncio.Event | None = None
        ctx._scope.execution = self
        for _, entry in ctx._scope.source_bindings:
            if entry is not None and entry.publication is not None and (pub := entry.publication()):
                if source := getattr(pub.scope, "execution", None):
                    if self.finished is None:
                        self.finished = asyncio.Event()
                    self.dependencies.add(source)
                    source.dependents.add(self)

    def task(self, work, *, cancel=True):
        # 工厂和立即启动的协程都可能重入卸载。前者返回的协程尚可关闭，后者需取消任务。
        if callable(work) and not self.signal.is_set():
            work = work()
        if self.signal.is_set():
            if inspect.iscoroutine(work):
                work.close()
            raise RuntimeError("插件正在卸载")
        if not inspect.iscoroutine(work):
            raise TypeError("task 需要协程或返回协程的函数")
        if asyncio.get_running_loop().get_task_factory() is None:
            task = asyncio.create_task(work)
        else:
            # 任务工厂可在 create_task 返回前运行插件，入口必须先取得本代任务归属。
            async def owned():
                self.tasks[asyncio.current_task()] = bool(cancel)
                return await work

            task = asyncio.create_task(owned())
            if task not in self.tasks:
                # 非立即执行的工厂可能在首轮之前取消外层任务，此时也要关闭内层协程。
                task.add_done_callback(lambda _: work.close())
        self.tasks[task] = bool(cancel)
        task.add_done_callback(self._done)
        if self.ctx is None or self.signal.is_set():
            task.cancel()
            raise RuntimeError("插件已卸载")
        if sys.platform == "darwin" and self.ctx._scope.pending_setups is not None:
            wake_ready(task.get_loop())
        return task

    def _done(self, task):
        if self.tasks.pop(task, None) is None:
            return
        if not task.cancelled() and (error := task.exception()) is not None:
            self.errors.append(error)

    def register(self, cleanup):
        if self.ctx is None or self.ctx.closed:
            raise RuntimeError("插件已卸载")
        if not callable(cleanup):
            raise TypeError("异步资源需要可调用的清理函数")
        release = _Cleanup(self, cleanup)
        self.stack[release] = None
        return release.__call__

    async def close(self):
        ctx = self.ctx
        if ctx is None:
            return
        self.signal.set()
        try:
            if self.batch is not None and any(s.publications for s in self.batch.scopes):
                self.batch.withdraw(ctx.registry)
            if self.tasks:
                # 任务已收尾时，不再额外等待一轮。
                if any(not task.done() for task in self.tasks):
                    await asyncio.sleep(0)
                unfinished = []
                for task, cancel in self.tasks.items():
                    if not task.done():
                        if cancel:
                            task.cancel()
                        unfinished.append(task)
                if unfinished:
                    await asyncio.gather(*unfinished, return_exceptions=True)
                for task in tuple(self.tasks):
                    self._done(task)
            for dependent in tuple(self.dependents):
                await dependent.finished.wait()
            # 逐个释放，即使某个清理器失败，也不能漏掉其余资源。
            failures = []
            while self.stack:
                try:
                    item, error = self.stack.popitem()
                    if error is not None:
                        raise error
                    if item.running:
                        await item()
                    elif item.owner is not None:
                        await item.drain()
                except asyncio.CancelledError as exc:
                    error = RuntimeError("插件清理被取消")
                    error.__cause__ = exc
                    failures.append(error)
                except Exception as exc:
                    failures.append(exc)
            if failures:
                if len(failures) == 1 and not self.errors:
                    raise failures[0]
                raise ExceptionGroup("插件清理失败", self.errors + failures)
        finally:
            try:
                if ctx._async_forks:
                    await ctx.adispose()
                else:
                    ctx.dispose()
            finally:
                ctx._scope.execution = None
                # 旧上下文仍可读取取消信号，执行对象与清理异常的回溯都不反向持有它。
                self.ctx = ctx = None
                for source in self.dependencies:
                    source.dependents.discard(self)
                self.dependencies.clear()
                if self.finished is not None:
                    self.finished.set()


class _Change:
    def __init__(self, callbacks, config, snapshot):
        self.callbacks = callbacks
        self.config = config
        self.snapshot = snapshot
        self.cancelled = self.committed = False
        self.error = None


class AsyncFork:
    """依赖通知只更新期望状态。每次启动与释放都在创建挂载的循环中串行完成。"""

    def __init__(self, parent, plugin, config, *, name=None, inject=None, optional=(), validate=None):
        if parent._pool is not None or parent._scope.pending_setups is not None:
            raise RuntimeError("异步挂载需要已提交的独立 Context")
        self.callback = getattr(plugin, "apply", plugin)
        if not callable(self.callback):
            raise TypeError("插件需要可调用的 apply")
        self.name = name or getattr(plugin, "name", None) or getattr(self.callback, "__name__", parent.name)
        self.parent = parent
        self.config = config
        self._baseline = _config_snapshot(config)
        self._validate = validate
        self._updates = {}
        self._revision = self._accepted = 0
        self.status = "waiting"
        self.error = None
        self._loop = asyncio.get_running_loop()
        self._watch = self._handle = None
        self._waiters = []
        self._scheduling = False
        self._driver = self._loading = self._active = self._transition_run = None
        self._change = self._applying = None
        self._target = None
        self._disposed = False
        self._epoch = 0
        if inject is None:
            inject = getattr(plugin, "inject", ())
        if isinstance(inject, dict):
            optional = inject.get("optional", optional)
            inject = inject.get("required", ())
        self._detach = parent.on_dispose(self._dispose)
        # 同步关闭子树时不会等待事件循环。让每个祖先都能等待这次挂载完成清理。
        owner = parent
        while owner is not None:
            if owner._async_forks is None:
                owner._async_forks = set()
            owner._async_forks.add(self)
            owner = owner._async_parent
        try:
            if inject or optional:
                self._watch = parent._child(self.name)
                self._handle = self._watch.inject(_names(inject), self._ready, optional=_names(optional))
            else:
                self._request(())
        except BaseException:
            self._detach()
            raise

    def _ready(self, ctx):
        self._notify(ctx._scope.source_bindings)
        return lambda: self._notify(None)

    def _notify(self, bindings):
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is self._loop:
            self._request(bindings)
        else:
            self._loop.call_soon_threadsafe(self._request, bindings)

    def _request(self, bindings, change=None):
        if self._disposed and bindings is not None:
            return
        self._target = bindings
        self._change = change
        self._epoch += 1
        if self._active is not None and change is None:
            self._active.signal.set()
        if self._loading is not None and self._loading is not asyncio.current_task():
            self._loading.cancel()
        if not self._scheduling and (self._driver is None or self._driver.done()):
            # 直接执行到首次 await，避免同步入口和无任务的清理各多轮询一次。
            self._scheduling = True
            try:
                # 试载保留旧任务，可立即开始。直接卸载时先让事件循环交付取消信号。
                eager = change is not None or self._active is None or not self._active.tasks
                self._driver = _schedule(self._loop, self._drive(), eager=eager)
            finally:
                self._scheduling = False

    async def _start(self, run, epoch):
        ctx = run.ctx
        with ctx._registration() as batch:
            result = await invoke(self.callback, ctx, *(() if self.config is _UNSET else (self.config,)))
            if result is not None:
                run.register(result)
            if epoch != self._epoch:
                raise asyncio.CancelledError
        run.batch = batch

    async def _drive(self):
        try:
            await self._transition()
        finally:
            # 等待者各自持有 Future，取消一个等待者不会取消驱动或误伤其他等待者。
            for waiter in self._waiters:
                if not waiter.done():
                    waiter.set_result(None)
            self._waiters.clear()

    async def _apply_change(self, change):
        old = self._active
        assert old is not None
        epoch = self._epoch
        self.status = "updating"
        self._loading = asyncio.current_task()
        trial = None

        def commit():
            change.committed = True
            self.config, self._baseline = change.config, change.snapshot
            if trial is not None:
                self._active = trial
            self.status = "active"

        try:
            if change.cancelled:
                return
            if change.callbacks is not None:
                for callback in change.callbacks:
                    if await invoke(callback, change.config) is False:
                        break
                    if epoch != self._epoch or change.cancelled:
                        return
                else:
                    commit()
                    return
            if epoch != self._epoch or change.cancelled:
                return
            ctx = self.parent._child(self.name)
            ctx._scope.source_bindings += self._target
            trial = self._transition_run = ctx._execution = Execution(ctx)
            if old.batch is not None:
                retiring = old.batch.scopes
            elif old.ctx is not None:
                retiring = (old.ctx._scope,)
            else:
                raise RuntimeError("插件已卸载")
            with ctx._registration(retiring=retiring, commit_hook=commit) as batch:
                trial.batch = batch
                result = await invoke(self.callback, ctx, change.config)
                if result is not None:
                    trial.register(result)
                if epoch != self._epoch or change.cancelled or ctx.closed:
                    raise asyncio.CancelledError
        except asyncio.CancelledError:
            self._clear_cancel()
            if epoch == self._epoch and not change.cancelled:
                change.error = RuntimeError("插件取消了配置更新")
        except Exception as exc:
            change.error = exc
        finally:
            self._loading = None
            self._applying = None
            if not change.committed:
                self.status = "active"
                # 依赖消失时保持等待中的最新有效配置，供下次重新挂载。
                if epoch != self._epoch and not self._disposed and self._change is None and not change.cancelled:
                    self.config, self._baseline = change.config, change.snapshot
            if trial is not None:
                try:
                    await self._retire(old if change.committed else trial)
                except Exception as exc:
                    if change.error is None:
                        change.error = exc
                    else:
                        change.error = ExceptionGroup("插件更新与清理均失败", [change.error, exc])

    def _owns_task(self, task):
        # 试载和退役的任务也由本次挂载等待，不能让它们反向卸载自己或父级。
        return (
            task is self._driver
            or task is self._loading
            or (self._active is not None and task in self._active.tasks)
            or (self._transition_run is not None and task in self._transition_run.tasks)
        )

    async def _retire(self, run, message="插件任务失败"):
        self._transition_run = run
        try:
            await run.close()
            if run.errors:
                raise ExceptionGroup(message, run.errors)
        finally:
            self._transition_run = None

    def _clear_cancel(self):
        assert self._loading is not None
        while self._loading.cancelling():
            self._loading.uncancel()

    async def _transition(self):
        while True:
            if self._change is not None:
                self._applying, self._change = self._change, None
                epoch = self._epoch
                await self._apply_change(self._applying)
                if epoch == self._epoch:
                    return
                continue
            if self._active is not None:
                self.status = "unloading"
                run, self._active = self._active, None
                try:
                    await self._retire(run)
                except Exception as exc:
                    self.error = exc
            if self._disposed:
                outstanding = [task for task, _ in self._updates.values() if task is not None]
                for task in outstanding:
                    task.cancel()
                if outstanding:
                    await asyncio.gather(*outstanding, return_exceptions=True)
                self.status = "disposed"
                owner = self.parent
                while owner is not None:
                    owner._async_forks.discard(self)
                    owner = owner._async_parent
                return
            if self._target is None:
                self.status = "waiting"
                return
            self.status = "loading"
            self.error = None
            epoch = self._epoch
            ctx = self.parent._child(self.name)
            ctx._scope.source_bindings += self._target
            run = self._active = ctx._execution = Execution(ctx)
            self._loading = asyncio.current_task()
            try:
                await self._start(run, epoch)
            except asyncio.CancelledError:
                if epoch != self._epoch:
                    self._clear_cancel()
                else:
                    self.error = RuntimeError("插件取消了初始化")
            except Exception as exc:
                self.error = exc
            finally:
                self._loading = None
            if epoch != self._epoch:
                continue
            if self.error is None:
                self.status = "active"
                return
            self._active = None
            try:
                await self._retire(run, "候选插件任务失败")
            except Exception as exc:
                self.error = ExceptionGroup("插件初始化与回滚均失败", [self.error, exc])
            if epoch == self._epoch:
                self.status = "failed"
                return

    def snapshot(self):
        run = self._active
        binding = self._handle.snapshot() if self._handle is not None else {}
        return {
            "plugin": self.name,
            "required": binding.get("required", []),
            "missing": binding.get("missing", []),
            "optional": binding.get("optional", []),
            "status": self.status,
            "tasks": len(run.tasks) if run is not None else 0,
            "pending_updates": len(self._updates),
            "aborting": run is not None and run.signal.is_set(),
            "error_type": type(self.error).__name__ if self.error is not None else "",
        }

    async def settle(self) -> str:
        while self._driver is not None:
            current = self._driver
            task = asyncio.current_task()
            if not current.done() and self._owns_task(task):
                raise RuntimeError("插件不能等待自身的生命周期")
            if not current.done():
                waiter = self._loop.create_future()
                self._waiters.append(waiter)
                try:
                    await waiter
                except asyncio.CancelledError:
                    if waiter in self._waiters:
                        self._waiters.remove(waiter)
                    raise
            current.result()
            if current is self._driver:
                break
        if self.error is not None:
            raise self.error
        return self.status

    async def set_inject(self, required, *, optional=()):
        """更新订阅后等待受影响的异步作用域收尾和重建。"""
        if self._disposed:
            raise RuntimeError("插件已卸载")
        if self._owns_task(asyncio.current_task()):
            raise RuntimeError("受管任务不能等待自身重新绑定")
        required, optional = _names(required), _names(optional)
        if not required and not optional:
            if self._watch is not None:
                self._watch.dispose()
                self._watch = self._handle = None
                self._request(())
        elif self._watch is None:
            watch = self.parent._child(self.name)
            try:
                handle = watch.inject(required, self._ready, optional=optional)
            except BaseException:
                watch.dispose()
                raise
            self._watch, self._handle = watch, handle
            if handle.snapshot()["status"] == "waiting":
                self._request(None)
        else:
            ids = tuple(map(self._watch._id, required))
            extras = tuple(map(self._watch._id, optional))
            assert self._handle is not None
            self._handle.reconfigure(self._watch._view(ids + extras), ids, extras)
        return await self.settle()

    async def update(self, config):
        """并行校验，较新的无效请求不阻止先前有效配置生效。"""
        if self._disposed:
            raise RuntimeError("插件已卸载")
        # 改配置可能重启整代，必须在登记更新和触发试载之前拒绝重入。
        if self._owns_task(asyncio.current_task()):
            raise RuntimeError("受管任务不能等待自身更新")
        self._revision += 1
        revision = self._revision
        # 验证器可能由任务工厂立即执行并触发更新。先占位，保证字典按版本号排序。
        self._updates[revision] = None, None
        try:
            if self._validate is not None:
                validator = self._loop.create_task(invoke(self._validate, config))
                self._updates[revision] = validator, self._updates[revision][1]
                if self._disposed or self._accepted > revision:
                    validator.cancel()
                try:
                    config = await validator
                except asyncio.CancelledError:
                    if not self._disposed and self._accepted < revision:
                        raise
            # 已被取代的请求不再等待其他验证。只有重叠更新才需要分配事件。
            while (
                not self._disposed
                and self._accepted < revision
                and (latest := next(reversed(self._updates))) > revision
            ):
                task, decided = self._updates[latest]
                if decided is None:
                    decided = asyncio.Event()
                    self._updates[latest] = task, decided
                await decided.wait()
            if self._disposed:
                raise RuntimeError("插件已卸载")
            if self._accepted > revision:
                raise UpdateSupersededError("已有更晚的有效配置")
            # 旧验证器可能仍在 finally 内释放资源，后续配置不能再次打断它。
            previous, self._accepted = self._accepted, revision
            for number, (task, decided) in reversed(self._updates.items()):
                if number <= previous:
                    break
                if number == revision:
                    continue
                if task is not None:
                    task.cancel()
                if decided is not None:
                    decided.set()
            snapshot = _config_snapshot(config)
            changed = _changed_keys(self._baseline, config)
            if changed == set() and self.status not in ("failed", "updating"):
                return self.status
            change = None
            active = self._active
            if (
                self.status in ("active", "updating")
                and active is not None
                and not active.signal.is_set()
                and active.ctx is not None
            ):
                callbacks = active.ctx._accept_callbacks(changed)
                change = _Change(callbacks, config, snapshot)
            else:
                self.config, self._baseline = config, snapshot
            self._request(self._target, change)
        finally:
            _, decided = self._updates.pop(revision)
            if decided is not None:
                decided.set()
        try:
            status = await self.settle()
        except asyncio.CancelledError:
            if change is not None and not change.committed:
                change.cancelled = True
                if change is self._applying and self._loading is not None:
                    self._loading.cancel()
                await self.settle()
            raise
        if change is not None:
            if not change.committed and self._accepted > revision:
                raise UpdateSupersededError("已有更晚的有效配置")
            if change.error is not None:
                raise change.error
        return status

    def _dispose(self):
        self._disposed = True
        if self._watch is not None:
            self._watch.dispose()
        if self.status != "disposed":
            self._notify(None)

    async def dispose(self) -> None:
        if self._owns_task(asyncio.current_task()):
            raise RuntimeError("受管任务不能等待自身卸载")
        self._detach()
        await self.settle()
