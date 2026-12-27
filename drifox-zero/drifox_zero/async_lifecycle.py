"""由调用方的 asyncio 循环驱动。同步插件不导入本模块，不创建后台循环。"""

from __future__ import annotations

import asyncio
import inspect
from contextlib import AsyncExitStack
from typing import Any

from .context import _UNSET, _changed_keys, _config_snapshot, _names


class UpdateSupersededError(RuntimeError):
    """更新已被更晚通过验证的配置取代。"""


async def invoke(callback, *args):
    try:
        result = callback(*args)
        if inspect.isawaitable(result):
            result = await result
        return result
    except SystemExit as exc:
        raise RuntimeError("插件请求退出") from exc


class Execution:
    """一次激活拥有独立的取消信号、任务和异步清理栈。"""

    def __init__(self, ctx):
        self.ctx = ctx
        self.signal = asyncio.Event()
        self.tasks = {}
        self.stack = AsyncExitStack()
        self.batch: Any = None
        self.errors = []
        self.dependencies = set()
        self.dependents = set()
        self.finished = asyncio.Event()
        ctx._scope.execution = self
        for _, entry in ctx._scope.source_bindings:
            if entry is not None and entry.publication is not None and (pub := entry.publication()):
                if source := getattr(pub.scope, "execution", None):
                    self.dependencies.add(source)
                    source.dependents.add(self)

    def task(self, work, *, cancel=True):
        if self.signal.is_set():
            if inspect.iscoroutine(work):
                work.close()
            raise RuntimeError("插件正在卸载")
        coroutine = work() if callable(work) else work
        if not inspect.iscoroutine(coroutine):
            raise TypeError("task 需要协程或返回协程的函数")
        task = asyncio.create_task(coroutine)
        self.tasks[task] = bool(cancel)
        task.add_done_callback(self._done)
        return task

    def _done(self, task):
        if self.tasks.pop(task, None) is None:
            return
        if not task.cancelled() and (error := task.exception()) is not None:
            self.errors.append(error)

    def register(self, cleanup):
        if self.ctx.closed:
            raise RuntimeError("插件已卸载")
        if not callable(cleanup):
            raise TypeError("异步资源需要可调用的清理函数")
        action = cleanup

        async def release():
            nonlocal action
            if action is not None:
                cb, action = action, None
                await invoke(cb)

        self.stack.push_async_callback(release)
        return release

    async def close(self):
        self.signal.set()
        try:
            if self.batch is not None and any(s.publications for s in self.batch.scopes):
                self.batch.withdraw(self.ctx.registry)
            if self.tasks:
                # 先给等待 signal 的任务一次主动退出的机会，再取消仍在运行的任务。
                await asyncio.sleep(0)
                for task, cancel in self.tasks.items():
                    if cancel and not task.done():
                        task.cancel()
                if unfinished := [task for task in self.tasks if not task.done()]:
                    await asyncio.gather(*unfinished, return_exceptions=True)
                # 完成回调可能仍在就绪队列中。释放前同步取回异常，回调重复进入时直接返回。
                for task in tuple(self.tasks):
                    self._done(task)
            for dependent in tuple(self.dependents):
                await dependent.finished.wait()
            try:
                await self.stack.aclose()
            except asyncio.CancelledError as exc:
                raise RuntimeError("插件清理被取消") from exc
        finally:
            try:
                await self.ctx.adispose()
            finally:
                self.ctx._scope.execution = None
                for source in self.dependencies:
                    source.dependents.discard(self)
                self.dependencies.clear()
                self.finished.set()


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
        self._driver = self._loading = self._active = None
        self._change = None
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
                # 有在途任务时先让事件循环交付取消信号，不在通知者的栈中抢先释放。
                eager = self._active is None or not self._active.tasks
                options: dict[str, Any] = {}
                if eager and self._loop.get_task_factory() is None and isinstance(self._loop, asyncio.BaseEventLoop):
                    options["eager_start"] = True
                self._driver = self._loop.create_task(self._drive(), **options)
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

    async def _apply_change(self):
        assert self._change is not None
        callbacks, previous, baseline, errors = self._change
        self._change = None
        epoch = self._epoch
        self.status = "updating"
        self._loading = asyncio.current_task()
        try:
            for callback in callbacks:
                if await invoke(callback, self.config) is False or epoch != self._epoch:
                    return False
        except asyncio.CancelledError:
            if epoch != self._epoch:
                self._clear_cancel()
                return False
            errors.append(RuntimeError("插件取消了配置更新"))
        except Exception as exc:
            errors.append(exc)
        finally:
            self._loading = None
        if epoch != self._epoch:
            return False
        if errors:
            self.config, self._baseline = previous, baseline
        self.status = "active"
        return True

    def _clear_cancel(self):
        assert self._loading is not None
        while self._loading.cancelling():
            self._loading.uncancel()

    async def _transition(self):
        while True:
            if self._change is not None and await self._apply_change():
                return
            if self._active is not None:
                self.status = "unloading"
                run, self._active = self._active, None
                try:
                    await run.close()
                    if run.errors:
                        self.error = ExceptionGroup("插件任务失败", run.errors)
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
                await run.close()
            except Exception as exc:
                self.error = exc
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
            if current is asyncio.current_task():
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
        self._revision += 1
        revision = self._revision
        decided = asyncio.Event()
        validator = self._loop.create_task(invoke(self._validate, config)) if self._validate else None
        self._updates[revision] = validator, decided
        try:
            if validator is not None:
                try:
                    config = await validator
                except asyncio.CancelledError:
                    if not self._disposed and self._accepted < revision:
                        raise
            while self._updates and (latest := max(self._updates)) > revision:
                await self._updates[latest][1].wait()
            if self._disposed:
                raise RuntimeError("插件已卸载")
            if self._accepted > revision:
                raise UpdateSupersededError("已有更晚的有效配置")
            self._accepted = revision
            for number, (task, _) in self._updates.items():
                if number < revision and task is not None:
                    task.cancel()
            snapshot = _config_snapshot(config)
            changed = _changed_keys(self._baseline, config)
            if changed == set() and self.status not in ("failed", "updating"):
                return self.status
            errors = []
            change = None
            if self.status == "active" and self._active is not None and not self._active.signal.is_set():
                callbacks = self._active.ctx._accept_callbacks(changed)
                if callbacks is not None:
                    change = callbacks, self.config, self._baseline, errors
            self.config, self._baseline = config, snapshot
            self._request(self._target, change)
        finally:
            del self._updates[revision]
            decided.set()
        status = await self.settle()
        if errors:
            raise errors[0]
        return status

    def _dispose(self):
        self._disposed = True
        if self._watch is not None:
            self._watch.dispose()
        if self.status != "disposed":
            self._notify(None)

    async def dispose(self) -> None:
        if self._active is not None and asyncio.current_task() in self._active.tasks:
            raise RuntimeError("受管任务不能等待自身卸载")
        self._detach()
        await self.settle()
