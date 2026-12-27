"""异步目录入口沿用同步加载器的作用域、授权、试载表和原子提交。"""

import asyncio
import inspect
import json
import os
from copy import deepcopy

from ..async_lifecycle import Execution, _schedule, invoke
from ..capabilities.catalog import service_owner
from ..context import Context, _names, _same_config
from ._entrypoint import HealthCheckError
from ._source_file import read_manifest_bytes
from .service_loader import _batch_steps


class Directory:
    def __init__(self, manager):
        self.manager = manager
        self.cleaning = set()
        self.loop = asyncio.get_running_loop()
        self.pending = set()
        self.wake = {}
        self.idle = asyncio.Event()
        self.idle.set()
        self.current = self.step = None
        self.worker = None
        self.errors = []

    def _on_loop(self, callback, *args):
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is self.loop:
            callback(*args)
        else:
            self.loop.call_soon_threadsafe(callback, *args)

    def retire(self, run):
        async def close():
            task = asyncio.current_task()
            self.cleaning.add(task)
            try:
                await run.close()
            finally:
                self.cleaning.discard(task)
            if run.errors:
                raise ExceptionGroup("插件任务失败", run.errors)

        run.signal.set()
        self.pending.add(_schedule(self.loop, close(), eager=not run.tasks))

    async def drain(self):
        while self.pending:
            tasks = tuple(self.pending)
            if all(task.done() for task in tasks):
                results = [asyncio.CancelledError() if task.cancelled() else task.exception() for task in tasks]
            else:
                results = await asyncio.shield(asyncio.gather(*tasks, return_exceptions=True))
            for task, result in zip(tasks, results):
                if task in self.pending and isinstance(result, BaseException):
                    self.errors.append(result)
            self.pending.difference_update(tasks)

    def _wake(self, scope):
        if not scope.closed:
            self.wake[scope.plugin] = scope
            if self.worker is None:
                self.worker = self.loop.create_task(self._rebind())

    async def _rebind(self):
        try:
            while self.wake:
                await self.idle.wait()
                names = tuple(name for name, scope in self.wake.items() if not scope.closed)
                self.wake.clear()
                if names and not self.manager.ctx.closed:
                    await self.update("reload", names)
        except Exception as exc:
            self.errors.append(exc)
        finally:
            self.worker = None

    def stop(self):
        if self.step is not None:
            self._on_loop(self.step.cancel)

    def _check(self):
        if asyncio.get_running_loop() is not self.loop:
            raise RuntimeError("请使用启动插件管理器的事件循环")

    def _report(self):
        if self.errors:
            errors, self.errors = self.errors, []
            raise BaseExceptionGroup("目录插件重绑定或清理失败", errors)

    def check_waiter(self):
        self._check()
        current = asyncio.current_task()
        if current in self.cleaning or current in (self.current, self.step):
            raise RuntimeError("插件不能等待自身的生命周期")

    async def settle(self):
        self.check_waiter()
        await self.idle.wait()
        while self.worker is not None:
            await asyncio.shield(self.worker)
        await self.drain()
        self._report()

    def stage(self, module, scope, pool, plugin):
        apply = hasattr(module, "apply")
        entry = getattr(module, "apply" if apply else "register_services", None)
        health = getattr(module, "__drifox_health__", None)
        asynchronous = inspect.iscoroutinefunction(entry) or getattr(module, "__drifox_async__", False) is True
        if not asynchronous and not inspect.iscoroutinefunction(health):
            return False
        scope.async_directory = True
        if health is not None:

            async def check():
                try:
                    if await invoke(health) is not True:
                        raise HealthCheckError("健康检查必须返回 True")
                except Exception as exc:
                    raise HealthCheckError(f"{plugin.name} 发布健康检查失败") from exc

            scope.pending_setups.health = check
        if not asynchronous:
            return False

        required = getattr(module, "inject", ()) if apply else ()
        optional = ()
        if isinstance(required, dict):
            optional = required.get("optional", ())
            required = required.get("required", ())
        ctx = Context(pool=pool)
        if required or optional:
            required, optional = _names(required), _names(optional)
            scope.inject_owners = {service_owner(ctx._id(key)) for key in (*required, *optional)}

        def begin(ready):
            if scope.pending_setups is None:
                # 宿主动态提供的依赖恢复时，同样通过完整试载再发布。
                self._on_loop(self._wake, scope)
                return

            async def mount():
                run = ready._execution = Execution(ready)
                ready.on_dispose(lambda: self._on_loop(self.retire, run))
                args = [deepcopy(plugin.manifest["config"])] if apply and "config" in plugin.manifest else []
                cleanup = await invoke(entry, ready if apply else pool, *args)
                if cleanup is not None:
                    run.register(cleanup)

            scope.pending_setups.async_setup = mount

        if required or optional:
            ctx.inject(required, begin, optional=optional)
        else:
            begin(ctx)
        return True

    def _read(self, action, names):
        manager = self.manager
        if action == "start":
            plugins = manager._scan()
            return plugins, tuple(name for name, info in plugins.items() if manager._changed(info))
        plugins = manager._plugins.copy()
        changed = []
        for name in dict.fromkeys(names):
            if not isinstance(name, str):
                raise TypeError("插件名必须为字符串")
            info = None if action == "unload" else manager._read(name)
            if info is None:
                if plugins.pop(name, None) is None:
                    continue
            elif action == "changes" and not manager._changed(info):
                continue
            else:
                plugins[name] = info
            changed.append(name)
        return plugins, tuple(changed)

    def needs_scan(self, candidates):
        """已全部导入的平面服务包只核对文件集合。加载器在提交前统一复读每个已导入文件。"""
        from ..manager import _source_revision

        if len(self.expected) != 1:
            return bool(self.expected)
        info = self.expected[0]
        sources = candidates[info.name]._service_inputs
        folder = info.path / "services"
        if not sources or any(file.parent != folder for file in sources):
            return True
        if folder.is_symlink() or info.path.is_symlink() or info.path.resolve(strict=True) != info.path:
            raise RuntimeError(f"{info.name} 注册期间插件目录已改变")
        with os.scandir(folder) as listing:
            names = set()
            for item in listing:
                if item.is_dir(follow_symlinks=False) or item.is_symlink():
                    return True
                if item.name.endswith(".py"):
                    names.add(item.name)
        if names != {file.name for file in sources}:
            return True
        revision = _source_revision(
            (file.relative_to(info.path).as_posix(), sources[file][1]) for file in sorted(sources)
        )
        manifest = info.path / ".drifox-plugin/plugin.json"
        if manifest.parent.is_symlink():
            return True
        if revision != info.revision or not _same_config(json.loads(read_manifest_bytes(manifest)), info.manifest):
            raise RuntimeError(f"{info.name} 注册期间清单或源码已改变，放弃本次发布")
        return False

    async def recheck(self):
        expected = self.expected

        def verify():
            for info in expected:
                current = self.manager._read(info.name)
                if (
                    current is None
                    or current.revision != info.revision
                    or not _same_config(current.manifest, info.manifest)
                ):
                    raise RuntimeError(f"{info.name} 注册期间清单或源码已改变，放弃本次发布")

        await asyncio.to_thread(verify)

    async def _invoke(self, step):
        if self.manager.ctx.closed:
            raise RuntimeError("管理器已关闭")
        self.step = asyncio.current_task()
        try:
            await invoke(step)
        finally:
            self.step = None

    async def update(self, action, names=()):
        self._check()
        manager = self.manager
        if not manager._updating.acquire(blocking=False):
            raise RuntimeError("插件目录正在更新，请稍后重试")
        self.idle.clear()
        self.current = asyncio.current_task()
        cancelling = self.current.cancelling() if self.current is not None else 0
        disabled = manager._disabled.copy()
        try:
            if action == "unload":
                manager._disabled.update(names)
            elif action == "enable":
                manager._disabled.difference_update(names)
            plugins, changed = await asyncio.to_thread(self._read, action, names)
            reasons, order, stage, removed = manager._plan(plugins, changed)
            reg = manager.ctx.registry
            if (
                action in ("start", "changes")
                and len(stage) == len(changed) == 1
                and not removed
                and manager._accept_config(stage[0])
            ):
                stage = []
            if stage or removed:
                # 试载受影响的注入链，避免上游先提交、下游异步初始化失败造成半更新。
                dirty = removed | {p.name for p in stage}
                active = reg._service_scopes
                while downstream := {
                    name
                    for name, scope in active.items()
                    if name not in dirty and dirty.intersection(getattr(scope, "inject_owners", ()))
                }:
                    dirty.update(downstream)
                self.expected = [plugins[name] for name in order if name in dirty and name not in removed]
                steps = _batch_steps(
                    reg, self.expected, standalone=True, remove=removed, owner=manager.ctx, runtime=self
                )
                try:
                    for step in steps:
                        await _schedule(self.loop, self._invoke(step))
                        if self.current is not None and self.current.cancelling() > cancelling:
                            raise asyncio.CancelledError
                finally:
                    steps.close()
                    self.expected = ()
            manager._install(plugins, order, reasons)
        except BaseException as exc:
            manager._disabled = disabled
            await self.drain()
            if self.errors:
                errors, self.errors = self.errors, []
                if isinstance(exc, asyncio.CancelledError):
                    exc.add_note(f"回滚清理失败 {len(errors)} 项")
                else:
                    raise BaseExceptionGroup("目录试载与回滚清理均失败", [exc, *errors]) from None
            raise
        else:
            await self.drain()
        finally:
            self.current = None
            manager._updating.release()
            self.idle.set()
        self._report()
        if action == "start":
            return manager.ctx
        if action == "changes":
            return changed
        return plugins.get(names[0])
