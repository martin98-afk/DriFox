"""作用域、事件和按服务可用性启动的插件。所有服务复用同一能力池和撤权机制。"""

from __future__ import annotations

import inspect
from collections import OrderedDict
from collections.abc import Callable, Iterable
from contextlib import AbstractAsyncContextManager, AbstractContextManager, AsyncExitStack, contextmanager
from types import FunctionType
from typing import TYPE_CHECKING, Any, cast

from .capabilities import catalog
from .capabilities.pool import CapabilityDenied, CapabilityPool, _guard_call, _ServiceView
from .capabilities.registry import CapabilityRegistry
from .capabilities.scope import PluginScope, TrialSetups

if TYPE_CHECKING:
    from .async_lifecycle import AsyncFork

_UNSET = object()


def _names(ids: str | Iterable[str]) -> tuple[str, ...]:
    return (ids,) if isinstance(ids, str) else tuple(ids)


def _call(fn, *args):
    try:
        value = fn(*args)
    except SystemExit as exc:
        raise RuntimeError("插件请求退出") from exc
    if value is None or type(value) is FunctionType:
        return value
    if inspect.iscoroutine(value) or inspect.isgenerator(value):
        value.close()
        raise TypeError("插件生命周期必须同步完成")
    if inspect.isawaitable(value) or inspect.isasyncgen(value):
        raise TypeError("插件生命周期必须同步完成")
    return value


class Service:
    """可选的有状态服务基类。子类实现 __call__，也可实现 start 和 stop。"""

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass


class _Registration(TrialSetups):
    """直接挂载的嵌套插件各有独立身份，最外层入口负责统一提交。"""

    def __init__(self, scope: PluginScope):
        super().__init__()
        self.scopes = [scope]

    def withdraw(self, registry):
        from .capabilities.injection import refresh_services
        from .capabilities.services import detach_inactive

        with registry._lock:
            entries = {
                key: pub.batch.entries[key] for scope in self.scopes for key, pub in (scope.publications or {}).items()
            }
            effects = detach_inactive(registry, (), entries)
        refresh_services(registry, effects, withdrawing=True)


class _EventListener:
    """每个订阅只保存一份状态，退订和旧快照共享同一个失效标记。"""

    __slots__ = ("lock", "listeners", "scope", "event", "callback", "prepend", "remove_once", "removed")

    def __init__(self, registry, scope, event, callback, prepend):
        self.lock = registry._lock
        self.listeners = registry._listeners
        self.scope = scope
        self.event = event
        self.callback = callback
        self.prepend = prepend
        self.remove_once: Callable | None = None
        self.removed = False

    def subscribe(self):
        with self.lock:
            self.subscribe_locked()

    def subscribe_locked(self):
        if self.scope.closed or self.removed:
            return
        listeners = self.listeners
        handlers = listeners.get(self.event)
        if self.prepend:
            if not isinstance(handlers, OrderedDict):
                handlers = listeners[self.event] = OrderedDict(handlers or {})
            handlers[self] = self
            handlers.move_to_end(self, last=False)
            return
        if handlers is None:
            handlers = listeners[self.event] = {}
        handlers[self] = self

    def unsubscribe(self):
        with self.lock:
            self.removed = True
            # 试载期间还未发布，及时放掉排队的绑定方法和回调引用。
            if (pending := self.scope.pending_setups) is not None:
                pending.pop(self.subscribe, None)
            listeners = self.listeners
            if handlers := listeners.get(self.event):
                handlers.pop(self, None)
                if not handlers:
                    listeners.pop(self.event, None)
        # 旧分发快照可能跨越异步等待，退订后不再让它持有插件回调。
        self.callback = None
        self.remove_once = None

    def take(self):
        with self.lock:
            return self.claim()

    def claim(self):
        if self.scope.closed or self.removed:
            return None
        callback = self.callback
        if self.remove_once is not None:
            self.remove_once()
        return callback


def _dispatch_cascade(handlers, params, finish):
    # 模块级递归避免闭包自引用，让事件参数在链结束时即可释放。
    for listener in handlers:
        if (fn := listener.take()) is None:
            continue
        called = False

        def proceed():
            nonlocal called
            if called:
                raise RuntimeError("不能重复调用下一层")
            called = True
            return _dispatch_cascade(handlers, params, finish)

        return fn(*params, proceed)
    return finish()


class Context:
    """独立根拥有自己的注册表。磁盘插件使用受清单约束的子上下文。"""

    def __init__(self, *, name: str = "root", pool: CapabilityPool | None = None, surface: str = "default"):
        self._pool = pool
        if pool is None:
            self.registry = CapabilityRegistry()
            self._scope = PluginScope(name, surface)
        else:
            if pool._scope is None:
                raise ValueError("插件上下文需要有效的能力池")
            self.registry = pool._registry
            self._scope = pool._scope
        self._acceptors = {}
        self._ready = None

    @property
    def surface(self) -> str:
        return self._pool._surface if self._pool is not None else self._scope.surface

    @property
    def name(self) -> str:
        return self._scope.plugin

    @property
    def closed(self) -> bool:
        return self._scope.closed

    def dispose(self) -> None:
        if self._pool is not None and getattr(self._pool, "_dispose_branch", None):
            self._pool.close()
        else:
            self._scope.close()

    def on_dispose(self, callback: Callable) -> Callable:
        return self._scope.on_dispose(callback)

    def enter_context[T](self, manager: AbstractContextManager[T]) -> T:
        """立即取得资源。异步插件统一在任务和下游退出后逆序释放。"""
        from .capabilities.resources import enter_context

        if self.closed or (self._execution is not None and self.signal.is_set()):
            raise RuntimeError("插件已卸载")
        return enter_context(self.on_dispose if self._execution is None else self.on_dispose_async, manager)

    async def enter_async_context[T](self, manager: AbstractAsyncContextManager[T]) -> T:
        """异步上下文管理器仅限异步插件。取得资源后即使同时卸载也保证收尾。"""
        run = self._run()
        if self.closed or run.signal.is_set():
            raise RuntimeError("插件已卸载")
        stack = AsyncExitStack()
        value = await stack.enter_async_context(manager)
        try:
            if run.signal.is_set():
                raise RuntimeError("插件正在卸载")
            run.register(stack.aclose)
        except BaseException:
            await stack.aclose()
            raise
        return value

    def on_rollback(self, callback: Callable) -> None:
        """登记自己产生的副作用的撤销动作。提交时解除，正常卸载不会执行。"""
        if not callable(callback) or (self._execution is None and inspect.iscoroutinefunction(callback)):
            raise TypeError("同步试载只能登记同步回调，异步试载可登记同步或异步回调")
        with self.registry._lock:
            pending = self._scope.pending_setups
            if self.closed or not isinstance(pending, TrialSetups):
                raise RuntimeError("只能在试载中登记补偿动作")
            undo = pending.compensation(callback)
            if self._execution is None:
                self.on_dispose(undo)
            else:
                self._execution.register(undo)

    _absent: tuple[str, ...] = ()
    _bound = None
    _isolated = None
    _last_service: tuple[str, _ServiceView] | None = None
    _execution = None
    _async_forks: set[Any] | None = None
    _async_parent: Context | None = None

    async def plugin_async(
        self, plugin, config=_UNSET, *, name: str | None = None, inject=None, optional=(), validate=None
    ) -> AsyncFork:
        """在当前事件循环挂载异步插件，缺失依赖时返回等待中的句柄。"""
        from .async_lifecycle import AsyncFork, invoke

        if validate is not None and config is not _UNSET:
            config = await invoke(validate, config)
        if self.closed:
            raise RuntimeError("插件已卸载")

        fork = AsyncFork(self, plugin, config, name=name, inject=inject, optional=optional, validate=validate)
        try:
            await fork.settle()
        except BaseException:
            fork._detach()
            if fork._driver is not None:
                await fork._driver
            raise
        return fork

    async def adispose(self) -> None:
        """同步释放已登记的资源，等待异步挂载结束。"""
        import asyncio

        from ._darwin_ready import stop_wake

        if not self._async_forks:
            self.dispose()
            if self._async_parent is None:
                stop_wake(asyncio.get_running_loop())
            return
        forks = tuple(self._async_forks)
        current = asyncio.current_task()
        if any(
            f._driver is current or f._loading is current or (f._active and current in f._active.tasks) for f in forks
        ):
            raise RuntimeError("插件不能等待自身卸载")
        self.dispose()
        errors = await asyncio.gather(*(f.settle() for f in forks), return_exceptions=True)
        if self._async_parent is None:
            stop_wake(asyncio.get_running_loop())
        if failures := [e for e in errors if isinstance(e, BaseException)]:
            raise BaseExceptionGroup("异步插件卸载失败", failures)

    def _run(self):
        if self._execution is None:
            raise RuntimeError("此操作需要异步插件作用域")
        return self._execution

    @property
    def signal(self):
        return self._run().signal

    def task(self, work, *, cancel=True):
        return self._run().task(work, cancel=cancel)

    def on_dispose_async(self, callback: Callable):
        run = self._run()
        if run.signal.is_set():
            raise RuntimeError("插件正在卸载")
        return run.register(callback)

    async def effect_async(self, setup: Callable):
        from .async_lifecycle import invoke

        run = self._run()
        if self.closed or run.signal.is_set():
            raise RuntimeError("插件已卸载")
        cleanup = await invoke(setup)
        if self.closed or run.signal.is_set():
            if callable(cleanup):
                await invoke(cleanup)
            raise RuntimeError("插件正在卸载")
        return run.register(cleanup)

    def _child(self, name: str) -> Context:
        if self.closed:
            raise RuntimeError("所属插件已卸载")
        if self._pool is not None:
            # 子功能不能自行改名绕过发布者身份，也不能扩大从清单取得的权限。
            allowed = self._pool.declared()
            branch = self._pool.branch(*(allowed if allowed is not None else self._pool.names()))
            return Context(pool=branch)
        child = object.__new__(Context)
        child._async_parent = self
        child.registry = self.registry
        child._isolated = self._isolated
        child._scope = PluginScope(name, self.surface)
        child._scope.source_bindings = self._scope.source_bindings
        child._pool = child._ready = None
        child._acceptors = {}
        return child

    def isolate(self, key: str | None = None, label=None) -> Context:
        """无参数时独立注册表。指定服务时只隔离该项，同一根下可用标签共享。"""
        if key is None:
            if label is not None:
                raise ValueError("共享标签需要指定服务")
            child = Context(name=self.name, surface=self.surface)
            child._async_parent = self
        else:
            if self._pool is not None:
                raise PermissionError("局部服务域由独立宿主创建")
            cid = self._canonical(key)
            if not catalog.service_owner(cid):
                raise ValueError("只能隔离命名服务")
            child = self._child(self.name)
            generation = child._scope.generation
            local = catalog.ScopedService(cid, generation)
            if label is not None:
                with self.registry._lock:
                    local = self.registry._realms.setdefault((cid, label), local)
            child._isolated = {**(self._isolated or {}), cid: local}
            pending = self._scope.pending_setups
            if isinstance(pending, _Registration):
                pending.scopes.append(child._scope)
                child._scope.pending_setups = pending

        # 父级释放时关闭子树。子树提前释放时也要注销父级回调，避免长寿命的
        # 根上下文一直持有已关闭的子树、注册表和事件监听器。
        def close_child():
            if not child.closed:
                child.dispose()

        child.on_dispose(self.on_dispose(close_child))
        return child

    def _id(self, key: str) -> str:
        cid = self._canonical(key)
        return self._isolated.get(cid, cid) if self._isolated else cid

    def _canonical(self, key: str) -> str:
        if "#" in key:
            raise ValueError("请使用公开服务名")
        if key.startswith("service.") or key in catalog.CATALOG:
            return key
        return f"service.{key}" if ":" in key else f"service.{self.name}:{key}"

    def snapshot(self) -> dict:
        """独立宿主可查询服务和订阅边，不执行插件代码或读取配置。"""
        from .capabilities.injection import _Injection

        if self._pool is not None:
            raise PermissionError("仅独立宿主可查看服务图")
        with self.registry._lock:
            bindings = {}
            for group in self.registry._effects.values():
                for effect in group:
                    if isinstance(effect, _Injection) and not effect.closed and not effect.scope.closed:
                        bindings[effect] = None
            return {
                "services": [
                    {"plugin": entry.owner, "id": cid}
                    for (cid, surface), entry in self.registry._entries.items()
                    if surface == self.surface and entry.publication is not None
                ],
                "bindings": [effect.snapshot() for effect in bindings if effect.pool._surface == self.surface],
                "async_forks": [fork.snapshot() for fork in self._async_forks or () if fork.parent is self],
            }

    def _view(self, ids: Iterable[str], *, lookup: bool = False) -> CapabilityPool:
        if self._pool is not None:
            return self._pool
        registry, scope = self.registry, self._scope
        with registry._lock:
            # 单项查找复用最近的受限视图。已命中的服务 ID 无需再枚举或判定前缀。
            if isinstance(ids, tuple) and not registry.UNGATED and 0 < len(ids) <= 4:
                if lookup and len(ids) == 1 and scope.surface != "runtime":
                    cid = ids[0]
                    recent = self._last_service
                    if recent is not None and recent[0] == cid:
                        cached = recent[1]
                        if cached._grant is scope.grant and cached._surface_version == registry._surface_versions.get(
                            scope.surface, 0
                        ):
                            registry._ensure_open()
                            return cached
                    if cid.startswith("service."):
                        pool = _ServiceView.from_services(registry, scope, ids)
                        entry = pool._providers.get(cid)
                        if entry is not None and entry.publication is not None:
                            self._last_service = (cid, pool)
                        return pool
                elif all(cid.startswith("service.") for cid in ids):
                    return _ServiceView.from_services(registry, scope, ids)
            return registry._build_pool_locked(self.surface, None, self.name, ids, False, scope)

    def get(self, key: str, default: Any = None) -> Any:
        cid = self._id(key)
        if self._bound is not None and cid in self._bound and not self.closed:
            return self._bound[cid]
        if cid in self._absent:
            return default
        pool = self._view((cid,), lookup=True)
        return pool[cid] if cid in pool else default

    def __getitem__(self, key: str):
        cid = self._id(key)
        if self._bound is not None and cid in self._bound and not self.closed:
            return self._bound[cid]
        if cid in self._absent:
            raise CapabilityDenied(self.name, cid, set(), reason="unavailable")
        return self._view((cid,), lookup=True)[cid]

    def provide(self, key: str, action: Callable):
        cid = self._id(key)
        if catalog.service_owner(cid) != self.name:
            raise PermissionError(f"{self.name} 不能发布 {cid}")
        if not callable(action):
            raise TypeError("服务必须可调用")
        pool = self._view((cid,))
        if (isinstance(action, Service) or self._ready is not None) and pool.status(cid) not in (
            "available",
            "unavailable",
        ):
            raise pool._denied(cid)
        # 托管服务在试载中完成启动检查。启动失败必须保留旧服务；尚未启动的实例不能 stop。
        stop = None
        if isinstance(action, Service):
            _call(action.start)
            try:
                stop = self.on_dispose(action.stop)
            except BaseException:
                _call(action.stop)
                raise
        try:
            if self._ready is not None:
                self._ready.provide(cid, action)
                return None
            withdraw = pool.provide(cid, cast(Callable, action))
        except BaseException:
            if stop is not None:
                stop()
            raise
        if stop is None:
            return withdraw

        def release():
            try:
                withdraw()
            finally:
                stop()

        return release

    @contextmanager
    def _registration(self, *, retiring=(), commit_hook=None):
        # 文件入口使用加载器的候选作用域。直接挂载也要等 apply 成功后才唤醒订阅者。
        if self._pool is not None or self._scope.pending_setups is not None:
            yield
            return
        pending = self._scope.pending_setups = _Registration(self._scope)
        notify = None
        try:
            yield pending
            with self.registry._lock:
                if retiring or any(scope.publications for scope in pending.scopes):
                    from .capabilities.services import prepare_swap

                    commit = prepare_swap(self.registry, retiring, pending.scopes)
                    notify = commit()
                    for previous in retiring:
                        previous.closed = True
                released = pending.seal()
                if commit_hook is not None:
                    commit_hook()
            del released
        finally:
            for scope in pending.scopes:
                scope.pending_setups = None
        if notify is not None:
            notify()
        for start in tuple(pending):
            start()
        pending.clear()

    def inject(self, required, setup: Callable, *, optional=()):
        """只在依赖就绪期间保留 setup 的资源和向下游发布的服务。"""
        ids = tuple(map(self._id, _names(required)))
        extras = tuple(map(self._id, _names(optional)))

        def activate(ready, bindings):
            child = self._child(self.name)
            ready.on_dispose(child.dispose)
            if bindings:
                child._scope.source_bindings += bindings
                # 注入已经完成服务取值及授权。只增加本次消费方的存活检查，避免重复建池。
                scope = child._scope

                def check(deferred=False):
                    if scope.closed:
                        raise CapabilityDenied(scope.plugin, "", set(), reason="disposed")

                if child._pool is not None and child._scope.pending_setups is not None:
                    child._absent = tuple(cid for cid, binding in bindings if binding is None)
                bound = {}
                for cid, binding in bindings:
                    if binding is None or binding.publication is None:
                        continue
                    action = ready[cid]
                    guarded = _guard_call(action, check, published=True, caller=scope.plugin)
                    if binding.direct:
                        from .capabilities.direct import inject as inject_direct

                        with self.registry._lock:
                            guarded = inject_direct(action, guarded, scope)
                    bound[cid] = guarded
                child._bound = bound
            child._ready = ready if self._pool is not None else None
            try:
                with child._registration() as batch:
                    result = _call(setup, child)
                if batch is not None and any(scope.publications for scope in batch.scopes):
                    ready._withdraw = lambda: batch.withdraw(self.registry)
                return result
            finally:
                child._ready = None
                if child._pool is None or child._scope.pending_setups is None:
                    child._bound = None

        from .capabilities.injection import inject

        return inject(self._view(ids + extras), ids, activate, optional=extras, _context=True)

    def effect(self, setup: Callable):
        return self._view(()).activate(setup)

    def accept(self, callback: Callable, *, keys: str | Iterable[str] | None = None) -> Callable:
        """只接收声明字段的变更。回调收到完整新配置，返回 False 时重新挂载。"""
        if not callable(callback):
            raise TypeError("配置接收器必须可调用")
        fields = None if keys is None else frozenset(_names(keys))
        if fields is not None and (not fields or any(not isinstance(key, str) or not key for key in fields)):
            raise ValueError("配置字段必须是非空字符串")
        token = object()
        remove = self.on_dispose(lambda: self._acceptors.pop(token, None))
        self._acceptors[token] = fields, callback
        return remove

    def _accept_callbacks(self, changed):
        if not self._acceptors and changed:
            return None
        handlers = tuple(self._acceptors.items())
        if not any(fields is None for _, (fields, _) in handlers):
            # 先核对整个差集。混合变更需要重启时，不能先让一部分回调改写旧实例。
            if changed is None or changed.difference(*(fields for _, (fields, _) in handlers)):
                return None
        return (
            callback
            for token, (fields, callback) in handlers
            if token in self._acceptors and (fields is None or (changed is not None and not fields.isdisjoint(changed)))
        )

    def _accept_update(self, changed, config):
        callbacks = self._accept_callbacks(changed)
        return callbacks is not None and all(_call(callback, config) is not False for callback in callbacks)

    def on(self, event: str, callback: Callable, *, once: bool = False, prepend: bool = False) -> Callable:
        if not callable(callback):
            raise TypeError("事件监听器必须可调用")
        listener = _EventListener(self.registry, self._scope, event, callback, prepend)
        with self.registry._lock:
            remove = self.on_dispose(listener.unsubscribe)
            if once:
                listener.remove_once = remove
            # 试载和嵌套挂载期间，旧实例仍是唯一可以接收事件的一代。
            pending = self._scope.pending_setups
            if pending is None:
                listener.subscribe_locked()
            else:
                pending[listener.subscribe] = None
        return remove

    def once(self, event: str, callback: Callable, *, prepend: bool = False) -> Callable:
        return self.on(event, callback, once=True, prepend=prepend)

    def _listeners(self, event):
        if self.closed:
            raise RuntimeError("所属插件已卸载")
        with self.registry._lock:
            handlers = self.registry._listeners.get(event)
            return tuple(handlers.values()) if handlers else ()

    def emit(self, event: str, *args, **kwargs) -> list:
        # 只有一个订阅时，快照和认领只需一次加锁。回调仍在锁外运行，允许重入和卸载。
        if self._scope.closed:
            raise RuntimeError("所属插件已卸载")
        fn = None
        with self.registry._lock:
            handlers = self.registry._listeners.get(event)
            if not handlers:
                return []
            if len(handlers) == 1:
                fn = next(iter(handlers.values())).claim()  # 已持有注册表锁
                pending = None
            else:
                pending = tuple(handlers.values())
        if pending is None:
            if fn is None:
                return [None]
            return [fn(*args, **kwargs) if kwargs else fn(*args)]
        # 前一个回调可以移除后一个，因此不能提前认领整批。
        if kwargs:
            return [fn(*args, **kwargs) if (fn := listener.take()) is not None else None for listener in pending]
        return [fn(*args) if (fn := listener.take()) is not None else None for listener in pending]

    async def emit_async(self, event: str, *args, **kwargs) -> list:
        """并发执行全部监听器。收齐所有结果后按登记顺序返回，失败时统一报告。"""
        if not (listeners := self._listeners(event)):
            return []
        import asyncio

        async def dispatch(listener):
            fn = listener.take()
            value = fn(*args, **kwargs) if fn is not None else None
            # 使用单元素元组区分正常返回的异常对象与实际抛出的异常。
            return (await value if inspect.isawaitable(value) else value,)

        outcomes = await asyncio.gather(
            *(dispatch(listener) for listener in listeners), return_exceptions=True
        )
        if errors := [result for result in outcomes if isinstance(result, BaseException)]:
            raise BaseExceptionGroup(f"事件 {event} 分发失败", errors)
        return [result[0] for result in outcomes if isinstance(result, tuple)]

    def bail(self, event: str, *args, **kwargs):
        """按顺序查询，首个非 None 值即为结果，包括 False 和 0。"""
        for listener in self._listeners(event):
            if (fn := listener.take()) is not None:
                result = fn(*args, **kwargs)
                if inspect.isawaitable(result):
                    if inspect.iscoroutine(result):
                        result.close()
                    raise TypeError("异步监听器请使用 bail_async")
                if result is not None:
                    return result

    async def bail_async(self, event: str, *args, **kwargs):
        for listener in self._listeners(event):
            if (fn := listener.take()) is not None:
                result = fn(*args, **kwargs)
                if inspect.isawaitable(result):
                    result = await result
                if result is not None:
                    return result

    def cascade(self, event: str, *args):
        """最后一个参数是终点函数，每个监听器可以决定是否继续。异步链由调用方 await。"""
        if not args or not callable(args[-1]):
            raise TypeError("cascade 需要终点函数")
        listeners = self._listeners(event)
        if not listeners:
            return args[-1]()
        return _dispatch_cascade(iter(listeners), args[:-1], args[-1])

    def plugin(self, plugin, config=_UNSET, *, name: str | None = None, inject=None, optional=()) -> Fork:
        """挂载函数或具有 apply 方法的对象。返回只控制这一挂载实例的句柄。"""
        callback = getattr(plugin, "apply", plugin)
        name = name or getattr(plugin, "name", None) or getattr(callback, "__name__", self.name)
        if not callable(callback):
            raise TypeError("插件需要可调用的 apply")
        if inject is None:
            inject = getattr(plugin, "inject", ())
        if isinstance(inject, dict):
            optional = inject.get("optional", optional)
            inject = inject.get("required", ())
        return Fork(self, name, callback, config, _names(inject), _names(optional))


def _config_snapshot(config):
    """单独保存比较基线，允许调用方复用配置字典，不调用插件对象的拷贝钩子。"""
    if type(config) is not dict:
        return _UNSET
    return _snapshot_value(config, {})


def _snapshot_value(value, copied):
    # 模块函数递归，不让自引用闭包把每次更新的整份配置留到下一次循环 GC。
    if type(value) is not dict and type(value) is not list:
        return value
    key = id(value)
    if key not in copied:
        copied[key] = _UNSET  # 循环引用不是 JSON 值，下一次更新按变更处理。
        copied[key] = (
            {k: _snapshot_value(v, copied) for k, v in value.items()}
            if type(value) is dict
            else [_snapshot_value(v, copied) for v in value]
        )
    return copied[key]


def _same_config(left, right) -> bool:
    """按 JSON 值比较，区分 False 与 0。自定义对象保留显式更新语义。"""
    if type(left) is not type(right):
        return False
    if type(left) is dict:
        return left.keys() == right.keys() and all(_same_config(value, right[k]) for k, value in left.items())
    if type(left) is list:
        return len(left) == len(right) and all(_same_config(a, b) for a, b in zip(left, right))
    return type(left) in (str, int, float, bool, type(None)) and left == right


def _changed_keys(old, config):
    if type(old) is not dict or type(config) is not dict:
        return None
    return {
        key for key in old.keys() | config.keys() if not _same_config(old.get(key, _UNSET), config.get(key, _UNSET))
    }


class Fork:
    """单次挂载的配置、依赖和清理边界。"""

    def __init__(self, parent, name, callback, config, required, optional):
        self.parent, self.name, self.callback = parent, name, callback
        self.required, self.optional = required, optional
        self.config = config
        self._baseline = _config_snapshot(config)
        self._updating = False
        self._container = self._active = self._handle = None
        self._disposed = False
        self.dispose = parent.on_dispose(self._dispose)
        try:
            self._start()
        except BaseException:
            self.dispose()
            raise

    def _apply(self, ctx):
        self._active = ctx
        result = _call(self.callback, ctx, *(() if self.config is _UNSET else (self.config,)))
        if result is not None:
            ctx.on_dispose(result)

    def _start(self):
        scope = self._container = self.parent._child(self.name)
        # 清单加载的分支通过 BranchScope 自动共用试载队列。直接挂载的子插件
        # 有独立的发布者身份，也须等最外层 apply 成功后再发布服务和启动依赖。
        pending = self.parent._scope.pending_setups if scope._pool is None else None
        if isinstance(pending, _Registration):
            pending.scopes.append(scope._scope)
            scope._scope.pending_setups = pending
        if self.required or self.optional:
            self._handle = scope.inject(self.required, self._apply, optional=self.optional)
        else:
            with scope._registration():
                self._apply(scope)

    def _dispose(self):
        self._disposed = True
        self._close()

    def _close(self):
        # 清理器可以反向调用 dispose()。先断开旧实例，避免重入时重复清理或重新挂载。
        container = self._container
        self._active = self._container = self._handle = None
        if container is not None:
            container.dispose()

    @property
    def status(self) -> str:
        if self._container is None or self._container.closed:
            return "disposed"
        return self._handle.snapshot()["status"] if self._handle is not None else "active"

    def snapshot(self) -> dict:
        if self._handle is not None:
            return self._handle.snapshot()
        return {
            "plugin": self.name,
            "status": self.status,
            "required": list(self.required),
            "optional": list(self.optional),
        }

    def set_inject(self, required, *, optional=()) -> None:
        """动态调整挂载的依赖。绑定不变时保留活动实例。"""
        if self.status == "disposed" or self._updating:
            raise RuntimeError("插件已卸载或正在更新")
        required, optional = _names(required), _names(optional)
        if (required, optional) == (self.required, self.optional):
            return
        self._updating = True
        try:
            if self._handle is not None and (required or optional):
                ctx = self._container
                assert ctx is not None
                ids = tuple(map(ctx._id, required))
                extras = tuple(map(ctx._id, optional))
                self._handle.reconfigure(ctx._view(ids + extras), ids, extras)
                self.required, self.optional = required, optional
                return
            previous = self.required, self.optional
            self._close()
            if self._disposed:
                return
            self.required, self.optional = required, optional
            try:
                self._start()
            except BaseException:
                self._close()
                self.required, self.optional = previous
                if not self._disposed:
                    self._start()
                raise
        finally:
            self._updating = False

    def update(self, config) -> None:
        self._update(config, restart=True)

    def _update(self, config, *, restart: bool, baseline=_UNSET) -> bool:
        """目录更新由加载器负责候选试载，未接受的配置不得先销毁旧作用域。"""
        if self.status == "disposed":
            raise RuntimeError("插件已卸载")
        if self._updating:
            raise RuntimeError("不能递归更新同一插件的配置")
        self._updating = True
        try:
            snapshot = _config_snapshot(config)
            if self._try_accept(config, self._baseline if baseline is _UNSET else baseline):
                self._baseline = snapshot
                return True
            if not restart:
                return False
            old = self.config
            self._close()
            if self._disposed:
                return False
            self.config = config
            try:
                self._start()
            except BaseException:
                self._close()
                self.config = old
                if not self._disposed:
                    self._start()
                raise
            self._baseline = snapshot
            return True
        finally:
            self._updating = False

    def _try_accept(self, config, old) -> bool:
        changed = _changed_keys(old, config)
        if changed == set() and self.status != "failed":
            return True
        active = self._active
        if active is None or active.closed:
            return False
        accepted = active._accept_update(changed, config)
        if self.status == "disposed":
            return True
        if accepted:
            self.config = config
        return accepted
