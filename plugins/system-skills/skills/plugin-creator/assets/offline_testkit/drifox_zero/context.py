"""作用域、事件和按服务可用性启动的插件。所有服务复用同一能力池和撤权机制。"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from typing import Any, cast

from .capabilities import catalog
from .capabilities.pool import CapabilityPool
from .capabilities.registry import CapabilityRegistry
from .capabilities.scope import PluginScope

_UNSET = object()


def _names(ids: str | Iterable[str]) -> tuple[str, ...]:
    return (ids,) if isinstance(ids, str) else tuple(ids)


def _call(fn, *args):
    try:
        value = fn(*args)
    except SystemExit as exc:
        raise RuntimeError("插件请求退出") from exc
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


class _Registration(dict):
    """直接挂载的嵌套插件各有独立身份，最外层入口负责统一提交。"""

    def __init__(self, scope: PluginScope):
        super().__init__()
        self.scopes = [scope]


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

    def _child(self, name: str) -> Context:
        if self.closed:
            raise RuntimeError("所属插件已卸载")
        if self._pool is not None:
            # 子功能不能自行改名绕过发布者身份，也不能扩大从清单取得的权限。
            allowed = self._pool.declared()
            branch = self._pool.branch(*(allowed if allowed is not None else self._pool.names()))
            return Context(pool=branch)
        child = object.__new__(Context)
        child.registry = self.registry
        child._scope = PluginScope(name, self.surface)
        child._scope.source_bindings = self._scope.source_bindings
        child._pool = child._ready = None
        child._acceptors = {}
        return child

    def isolate(self) -> Context:
        """创建拥有独立服务和事件空间的子树。"""
        child = Context(name=self.name, surface=self.surface)

        # 父级释放时关闭子树。子树提前释放时也要注销父级回调，避免长寿命的
        # 根上下文一直持有已关闭的子树、注册表和事件监听器。
        def close_child():
            if not child.closed:
                child.dispose()

        child.on_dispose(self.on_dispose(close_child))
        return child

    def _id(self, key: str) -> str:
        if key.startswith("service.") or key in catalog.CATALOG:
            return key
        return f"service.{key}" if ":" in key else f"service.{self.name}:{key}"

    def _view(self, ids: Iterable[str]) -> CapabilityPool:
        if self._pool is not None:
            return self._pool
        with self.registry._lock:
            return self.registry._build_pool_locked(self.surface, None, self.name, ids, False, self._scope)

    def get(self, key: str, default: Any = None) -> Any:
        cid = self._id(key)
        pool = self._view((cid,))
        return pool[cid] if cid in pool else default

    def __getitem__(self, key: str):
        cid = self._id(key)
        return self._view((cid,))[cid]

    def provide(self, key: str, action: Callable):
        cid = self._id(key)
        if catalog.service_owner(cid) != self.name:
            raise PermissionError(f"{self.name} 不能发布 {cid}")
        if not callable(action):
            raise TypeError("服务必须可调用")
        pool = self._view((cid,))
        if pool.status(cid) not in ("available", "unavailable"):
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
    def _registration(self):
        # 文件入口使用加载器的候选作用域。直接挂载也要等 apply 成功后才唤醒订阅者。
        if self._pool is not None or self._scope.pending_setups is not None:
            yield
            return
        pending = self._scope.pending_setups = _Registration(self._scope)
        notify = None
        try:
            yield
            with self.registry._lock:
                if any(scope.publications for scope in pending.scopes):
                    from .capabilities.services import prepare_swap

                    commit = prepare_swap(self.registry, (), pending.scopes)
                    notify = commit()
        finally:
            for scope in pending.scopes:
                scope.pending_setups = None
        if notify is not None:
            notify()
        for start in tuple(pending):
            start()

    def inject(self, required, setup: Callable, *, optional=()):
        """只在依赖就绪期间保留 setup 的资源和向下游发布的服务。"""
        ids = tuple(map(self._id, _names(required)))
        extras = tuple(map(self._id, _names(optional)))

        def activate(ready, bindings):
            child = self._child(self.name)
            ready.on_dispose(child.dispose)
            if bindings:
                child._scope.source_bindings += bindings
            child._ready = ready if self._pool is not None else None
            try:
                with child._registration():
                    return _call(setup, child)
            finally:
                child._ready = None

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

    def _accept_update(self, changed, config):
        handlers = tuple(self._acceptors.items())
        if not any(fields is None for _, (fields, _) in handlers):
            # 先核对整个差集。混合变更需要重启时，不能先让一部分回调改写旧实例。
            if changed is None or changed.difference(*(fields for _, (fields, _) in handlers)):
                return False
        for token, (fields, callback) in handlers:
            if token not in self._acceptors or (fields is not None and (changed is None or fields.isdisjoint(changed))):
                continue
            if _call(callback, config) is False:
                return False
        return True

    def on(self, event: str, callback: Callable, *, once: bool = False) -> Callable:
        if not callable(callback):
            raise TypeError("事件监听器必须可调用")
        listeners = self.registry._listeners
        token = object()

        def subscribe():
            with self.registry._lock:
                if not self.closed and not removed:
                    listeners.setdefault(event, {})[token] = invoke

        def unsubscribe():
            nonlocal removed
            with self.registry._lock:
                removed = True
                if handlers := listeners.get(event):
                    handlers.pop(token, None)
                    if not handlers:
                        listeners.pop(event, None)

        def invoke(*args, **kwargs):
            with self.registry._lock:
                if self.closed or token not in listeners.get(event, {}):
                    return None
                if once:
                    remove()
            return callback(*args, **kwargs)

        with self.registry._lock:
            removed = False
            remove = self.on_dispose(unsubscribe)
            # 试载和嵌套挂载期间，旧实例仍是唯一可以接收事件的一代。
            pending = self._scope.pending_setups
            if pending is None:
                subscribe()
            else:
                pending[subscribe] = None
        return remove

    def once(self, event: str, callback: Callable) -> Callable:
        return self.on(event, callback, once=True)

    def emit(self, event: str, *args, **kwargs) -> list:
        if self.closed:
            raise RuntimeError("所属插件已卸载")
        with self.registry._lock:
            handlers = tuple(self.registry._listeners.get(event, {}).values())
        return [fn(*args, **kwargs) for fn in handlers]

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
    copied = {}

    def snapshot(value):
        if type(value) not in (dict, list):
            return value
        key = id(value)
        if key not in copied:
            copied[key] = _UNSET  # 循环引用不是 JSON 值，下一次更新按变更处理。
            copied[key] = (
                {k: snapshot(v) for k, v in value.items()} if type(value) is dict else [snapshot(v) for v in value]
            )
        return copied[key]

    return snapshot(config)


def _same_config(left, right) -> bool:
    """按 JSON 值比较，区分 False 与 0。自定义对象保留显式更新语义。"""
    if type(left) is not type(right):
        return False
    if type(left) is dict:
        return left.keys() == right.keys() and all(_same_config(value, right[k]) for k, value in left.items())
    if type(left) is list:
        return len(left) == len(right) and all(_same_config(a, b) for a, b in zip(left, right))
    return type(left) in (str, int, float, bool, type(None)) and left == right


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
        changed = None
        if type(old) is dict and type(config) is dict:
            changed = {
                key
                for key in old.keys() | config.keys()
                if not _same_config(old.get(key, _UNSET), config.get(key, _UNSET))
            }
            if not changed and self.status != "failed":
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
