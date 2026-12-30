# -*- coding: utf-8 -*-
"""能力池视图 —— 按插件声明裁剪的能力访问面。

设计要点：
- 惰性求值：provider 只在首次 ``pool[cap_id]`` 时执行并缓存（构建池不跑 40 个 provider）
- 首次触达记一行 [CapabilityAudit]（high 级用 WARNING），不刷屏
- 未授权抛 CapabilityDenied，消息里带可直接照做的修复指引
- provider 单参 (host) 或双参 (host, PoolContext)，按参数个数分派
"""

from __future__ import annotations

import inspect
import logging
from collections.abc import Iterable
from collections.abc import Set as AbstractSet
from contextlib import AbstractContextManager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from functools import partial, update_wrapper
from types import CoroutineType, FunctionType, MappingProxyType, MethodType
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Set

from drifox_zero.capabilities import catalog
from drifox_zero.contracts.capabilities import (
    CapabilityLevel,
    InjectedCapabilities,
    InjectionHandle,
    PoolContext,
    ServiceGroupHandle,
)

logger = logging.getLogger(__name__)


def provider_arity(provider: Any) -> int:
    """provider 接受的定位参数个数（1 = (host)，2 = (host, ctx)）。

    registry 注册时会把结果缓存到 provider._cap_arity；未经过 registry 的
    provider（测试直构、手工创建）在此实时探测，保证两种路径行为一致。
    """
    cached = getattr(provider, "_cap_arity", None)
    if cached is not None:
        return int(cached)
    # 普通 Python 函数的 co_argcount 已包含仅限位置的参数，不必为每代工厂构造 Signature。
    if (
        type(provider) is FunctionType
        and "__wrapped__" not in vars(provider)
        and "__signature__" not in vars(provider)
        and "__text_signature__" not in vars(provider)
    ):
        arity = provider.__code__.co_argcount
    else:
        try:
            params = inspect.signature(provider).parameters.values()
            arity = sum(p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD) for p in params)
        except TypeError, ValueError:
            arity = 1
    try:
        setattr(provider, "_cap_arity", arity)
    except AttributeError, TypeError:
        pass
    return arity


class CapabilityDenied(PermissionError):
    """插件未获授权访问某能力。"""

    def __init__(
        self, plugin: str, cap_id: str, declared: Optional[AbstractSet[str]], *, reason: str = "undeclared"
    ) -> None:
        name = plugin or "(builtin)"
        self.reason = reason
        if reason == "disposed":
            hint = "当前实例已卸载，请从新实例的上下文取能力池"
        elif reason == "unavailable":
            hint = "当前入口尚未提供该能力，请检查提供者的加载状态"
        elif reason == "unsupported_surface":
            hint = "该能力不支持当前入口，请检查入口声明"
        elif reason == "unknown":
            hint = "能力目录中没有这个 ID，请检查拼写和宿主版本"
        elif reason == "restricted":
            hint = "当前子视图未包含该能力，请检查父功能传入的 ID"
        elif reason == "replaced":
            hint = "提供者已更换，请重新取用该能力"
        elif declared is None:
            hint = "该插件未声明 capabilities 清单，已按兼容期规则处理"
        else:
            hint = f'在 .drifox-plugin/plugin.json 的 capabilities 数组加入 "{cap_id}" 后重载插件'
        super().__init__(f"插件 {name} 未获授权能力 {cap_id}。{hint}")
        self.plugin = plugin
        self.cap_id = cap_id
        self.declared = declared


@dataclass(slots=True, weakref_slot=True, eq=False)
class PoolSpec:
    """同一入口、同一声明可共享只读实现表。换代只将旧表标为过期，不持有宿主或授权。"""

    providers: Mapping[str, Any]
    ungated: frozenset[str]
    legacy: Mapping[str, Any]
    allowed: frozenset[str]
    stale: bool = False
    # 显式声明的反向索引随最后一个规格回收，兼容池不占用索引桶。
    service_groups: tuple = ()
    has_service_grants: bool = False


_GUARDED_ACTIONS = catalog.FLAGS.get("guard", frozenset())
_GUARDED_FACTORIES = catalog.FLAGS.get("factory", frozenset())
_SELF_GUARDED = catalog.FLAGS.get("managed", frozenset())


def _function(value: Any) -> bool:
    if not callable(value) or isinstance(value, type):
        return False
    return (
        inspect.isfunction(value)
        or inspect.ismethod(value)
        or inspect.isbuiltin(value)
        or isinstance(value, partial)
        or inspect.iscoroutinefunction(type(value).__call__)
    )


def _guard_actions(actions: dict, check: Callable[[], None]) -> dict:
    """命令字典可被多个插件共享，保留数据和返回值语义，避免修改原对象。"""
    # 命令表也可以用有状态的同步可调用对象实现，类型对象仍作为数据原样返回。
    guarded = {
        name: _guard_call(fn, check) for name, fn in actions.items() if callable(fn) and not isinstance(fn, type)
    }
    return {**actions, **guarded} if guarded else actions


def _factory_result(value, check):
    # 工厂初始化期间可能重入宿主或跨越一次重载。交付前复核，并保护以后取出的操作。
    check()
    if type(value) is dict:
        return _guard_actions(value, check)
    from drifox_zero.capabilities.facets import ReadOnlyFacade

    if type(value) is ReadOnlyFacade:
        return value._guarded(lambda method: _guard_call(method, check))
    return value


# 异步服务可以经注入代理、会话路由和其它服务转发。只传递复核函数，不给插件增加保留参数。
_dispatch_checks: ContextVar[tuple[Callable, ...]] = ContextVar("service_dispatch_checks", default=())

# 服务调用者的插件名栈。调用方池在真正进入插件服务前压入自身身份，服务实现（例如
# 界面工坊的挂载）据此把产生的位置归属到对应插件，不需要插件在调用参数里自报身份。
_service_caller: ContextVar[str] = ContextVar("service_caller", default="")


def current_service_caller() -> str:
    """当前正在执行的插件服务调用方插件名（最内层消费方）；不在服务调用中时返回空串。

    在服务调用期间派生的后台任务/协程会继承该上下文，服务实现内应只在当前
    调用栈内读取，不应长期缓存返回值。
    """
    # ContextVar 的 token 已保留上一层调用者，退出时自动恢复，异步任务仍有独立上下文。
    return _service_caller.get()


def check_dispatch() -> None:
    """在真正发送跨进程请求前重新核对调用链上的消费方、授权和依赖。"""
    for check in _dispatch_checks.get():
        check(deferred=True)


class _DeferredCall:
    """同步包装器已经创建了协程。外层 Task 若在首拍前取消，也要关闭尚未交付的内层协程。

    ``caller`` 只在 ``published`` 路径（服务调用）生效，与调用方池压栈的语义一致。
    """

    __slots__ = ("pending", "caller")

    def __init__(self, pending, caller: str = ""):
        self.pending = pending
        self.caller = caller

    def __del__(self):
        if self.pending is not None:
            self.pending.close()

    async def run(self, check, factory, published):
        pending, self.pending = self.pending, None
        if pending is None:
            raise RuntimeError("协程已交付，不能重复执行")
        try:
            if published:
                check(deferred=True)
            else:
                check()
        except BaseException:
            pending.close()
            raise
        if published:
            token = _dispatch_checks.set((*_dispatch_checks.get(), check))
            try:
                with _service_caller.set(self.caller) if self.caller else nullcontext():
                    result = await pending
                    check(deferred=True)
                    return result
            finally:
                _dispatch_checks.reset(token)
        result = await pending
        return _factory_result(result, check) if factory else result


def _guard_call(
    fn, check: Callable[..., None], *, factory: bool = False, published: bool = False, resolve=None, caller: str = ""
):
    """同步命令、异步命令及返回协程的同步包装器共用同一代授权。"""
    if published:
        asynchronous = bool(fn.__code__.co_flags & inspect.CO_COROUTINE)
    else:
        # 普通函数和绑定方法没有协程标记或 partialmethod 元数据时，直接读取本次绑定的代码。
        # 装饰器、自定义可调用对象等仍交给 inspect，不跨插件、跨代缓存授权或包装器。
        target = fn.__func__ if type(fn) is MethodType else fn
        if type(target) is FunctionType and not vars(target):
            asynchronous = bool(target.__code__.co_flags & inspect.CO_COROUTINE)
        else:
            asynchronous = inspect.iscoroutinefunction(fn) or inspect.iscoroutinefunction(type(fn).__call__)
    if asynchronous:

        async def invoke_async(*args, **kwargs):
            check()
            if published:
                token = _dispatch_checks.set((*_dispatch_checks.get(), check))
                try:
                    with _service_caller.set(caller) if caller else nullcontext():
                        result = await fn(*args, **kwargs)
                        # 从执行器返回到事件循环之间也可能撤权。只丢弃结果，不重试操作。
                        check(deferred=True)
                        return result
                finally:
                    _dispatch_checks.reset(token)
            result = await fn(*args, **kwargs)
            return _factory_result(result, check) if factory else result

        return invoke_async if published else update_wrapper(invoke_async, fn)

    def invoke(*args, **kwargs):
        check()
        # 同步服务直接解析本代操作，省去第二层可变参数转发。解析器只弱引用发布者，
        # 每次仍在锁内检查代际、授权、依赖和回合版本，释放锁后再执行用户代码。
        action = resolve() if resolve is not None else fn
        if caller:
            with _service_caller.set(caller):
                result = action(*args, **kwargs) if kwargs else action(*args)
        else:
            result = action(*args, **kwargs) if kwargs else action(*args)
        if isinstance(result, CoroutineType) and inspect.getcoroutinestate(result) == inspect.CORO_CREATED:
            # 只接管尚未执行的原生协程。外部 Task/Future 的调度和取消仍由原调用方管理。
            return _DeferredCall(result, caller).run(check, factory, published)
        return _factory_result(result, check) if factory else result

    return invoke if published else update_wrapper(invoke, fn)


class CapabilityPool(Mapping):
    """插件能力池视图（dict 风格，只读）。"""

    @classmethod
    def empty(cls, plugin: str, surface: str, host: Any = None) -> CapabilityPool:
        """未能绑定调用上下文时，显式拒绝所有能力。"""
        return cls(plugin=plugin, surface=surface, host=host, declared=set(), providers={}, ungated=set())

    def __init__(
        self,
        *,
        plugin: str,
        surface: str,
        host: Any,
        declared: Optional[AbstractSet[str]],
        providers: Mapping[str, Any],
        ungated: AbstractSet[str],
        legacy_providers: Optional[Mapping[str, Any]] = None,
        allowed: frozenset[str] | None = None,
        registry: Any = None,
        scope: Any = None,
        spec: PoolSpec | None = None,
    ) -> None:
        self._plugin = plugin or ""
        self._surface = surface
        self._spec = spec
        self._limit: frozenset[str] | None = None
        self._host = host
        self._declared = None if declared is None else frozenset(declared)
        # 手动构建的池防御性拷贝，注册表提供的索引已冻结，可以在不同宿主间共享。
        self._providers = dict(providers) if allowed is None else providers
        self._ungated = frozenset(ungated)
        self._legacy_providers = (
            dict(legacy_providers or {}) if allowed is None or legacy_providers is None else legacy_providers
        )
        self._allowed_set = frozenset(providers) | self._ungated if allowed is None else allowed
        self._registry = registry
        self._scope = scope
        if scope is None and registry is not None and self._plugin:
            self._scope = registry.scope_for(self._plugin, surface)
        self._grant = self._scope.grant if self._scope else None
        self._ceiling = None
        self._surface_version = registry._surface_versions.get(surface, 0) if registry is not None else 0
        self._values: Dict[str, Any] = {}
        # 有注册表时审计已跨池去重，仅独立构造的池需要自己的集合。
        self._audited: set[str] | None = set() if registry is None else None

    # ── Mapping 协议 ──

    def __contains__(self, cap_id: object) -> bool:
        return isinstance(cap_id, str) and cap_id in self._allowed()

    def __iter__(self) -> Iterator[str]:
        return iter(sorted(self._allowed()))

    def __len__(self) -> int:
        return len(self._allowed())

    def __getitem__(self, cap_id: str) -> Any:
        if cap_id not in self._allowed():
            raise self._denied(cap_id)
        if cap_id in self._values:
            return self._values[cap_id]
        return self._materialize(cap_id, cap_id, self._providers.get(cap_id))

    def _materialize(self, key: str, cap_id: str, binding: Any) -> Any:
        self._audit(cap_id)
        legacy = key.removeprefix("\x00legacy::") if key != cap_id else ""
        provider = binding
        if legacy and isinstance(binding, tuple):
            provider = binding[1]
        elif not legacy and self._registry is not None:
            provider = binding.provider
        # 在构造 provider 前捕获当前授权。长期使用的代理和延迟执行的动作沿用同一检查。
        check = None
        if self._scope is not None and (
            self._limit is not None
            or cap_id in _GUARDED_ACTIONS
            or ((spec := catalog.get(cap_id)) and spec.level is CapabilityLevel.HIGH)
        ):
            check = self._access_check(legacy, cap_id, binding)
        network = self._registry.process_pool if self._registry is not None else None
        if not legacy and network is not None and network.imports(cap_id, self._surface):
            if not self._plugin or self._scope is None:
                raise CapabilityDenied(self._plugin, cap_id, self._declared, reason="restricted")
            check = check or self._access_check(legacy, cap_id, binding)
            value = network.bind(self._plugin, self._surface, cap_id, self._host, check)
        else:
            value = None if provider is None else self._call(provider, check)
        if self._surface == "runtime" and not legacy and self._registry is not None and _function(value):
            from drifox_zero.turns import route

            value = route(binding, value)
        # 元数据读取和包装可触发插件的属性访问器。先在锁外完成，最后一道检查之后只写缓存。
        # 自管任务仍在入队和交付时复核，保留其已卸载时的 RuntimeError 契约。
        if self._scope is not None and cap_id not in _SELF_GUARDED:
            publication = None if legacy else getattr(binding, "publication", None)
            if publication is not None and self._registry is not None:
                # 插件服务统一返回引擎生成的同步或异步转发函数，无需为每个消费方重新反射和复制元数据。
                assert check is not None
                # runtime 额外包有会话版本路由，保留其完整调用路径。
                resolve = getattr(binding, "resolve_service", None) if self._surface != "runtime" else None
                value = _guard_call(value, check, published=True, resolve=resolve, caller=self._plugin)
            elif _function(value):
                check = check or self._access_check(legacy, cap_id, binding)
                value = _guard_call(value, check, factory=cap_id in _GUARDED_FACTORIES)
            elif type(value) is dict:
                check = check or self._access_check(legacy, cap_id, binding)
                value = _guard_actions(value, check)
        # provider 可能重入宿主。发布时核对注册条目，注销再装回同一个函数也属新一代。
        with self._registry._lock if self._registry is not None else nullcontext():
            if cap_id not in self._allowed():
                raise self._denied(cap_id)
            current = self._legacy_providers.get(legacy) if legacy else self._providers.get(cap_id)
            if current is not binding:
                raise CapabilityDenied(self._plugin, cap_id, self._declared, reason="replaced")
            if not legacy and self._registry is not None and getattr(binding, "direct", False) and check is not None:
                from .direct import bind

                value = bind(self, cap_id, binding, value, check)
            return self._values.setdefault(key, value)

    def _access_check(self, legacy: str, cap_id: str, binding) -> Callable[[], None]:
        """已发出的操作也核对其注册和授权，不持有宿主或整个池。"""
        scope, registry, grant = self._scope, self._registry, self._grant
        assert scope is not None and registry is not None and grant is not None
        plugin, surface = self._plugin, self._surface
        generation = self._surface_version

        def check(deferred=False):
            nonlocal generation
            if scope.closed:
                raise CapabilityDenied(plugin, cap_id, set(), reason="disposed")
            if grant.ceiling is not None and cap_id not in grant.ceiling and cap_id not in registry.UNGATED:
                raise CapabilityDenied(plugin, cap_id, set())
            if not deferred and generation == registry._surface_versions.get(surface, 0):
                return
            with registry._lock:
                entries = registry._entries
                source = None
                if deferred:
                    # 已绑定的候选服务在提交前只对本批试载可见。回滚或提交后立即回到正式表。
                    source = binding.publication()
                    if source is not None and source.trial_entries is not None:
                        entries = source.trial_entries
                entry = entries.get((cap_id, surface))
                current = registry._legacy_entries.get((legacy, surface)) if legacy else entry
                if scope.closed:
                    raise CapabilityDenied(plugin, cap_id, set(), reason="disposed")
                # 等待注册表锁期间可能恰好撤权，甚至重新授权。旧操作仍受原 grant 限制。
                if grant.ceiling is not None and cap_id not in grant.ceiling and cap_id not in registry.UNGATED:
                    raise CapabilityDenied(plugin, cap_id, set())
                if entry is None:
                    raise CapabilityDenied(plugin, cap_id, set(), reason="unavailable")
                if current is not binding:
                    raise CapabilityDenied(plugin, cap_id, set(), reason="replaced")
                if deferred:
                    # 延后执行和进程派发时，上游可能已换代而消费方仍在等待通知。
                    if source is None or not source._live() or not source._dependencies_live(entries):
                        raise CapabilityDenied(plugin, cap_id, set(), reason="disposed")
                generation = registry._surface_versions.get(surface, 0)

        return check

    # ── 查询辅助 ──

    def restrict(self, *cap_ids: str) -> CapabilityPool:
        """向子功能传递只含指定 ID 的惰性池。继承当前加载实例和授权上限，不向宿主申请新权限。"""
        return self._derive(cap_ids, branch=False)

    def branch(self, *cap_ids: str, owner: Any = None) -> CapabilityPool:
        """为面板或功能创建独立的最小权限作用域。提前 close 或随 owner 销毁。"""
        child = self._derive(cap_ids, branch=True)
        if owner is not None:
            from drifox_zero.application import extension

            bind_owner = extension("bind_owner")

            try:
                if bind_owner is None:
                    raise RuntimeError("未注册资源宿主绑定器")
                bind_owner(child._scope, owner)
            except BaseException:
                child.close()
                raise
        return child

    def close(self) -> None:
        """只能关闭本次 branch 创建的作用域，普通 restrict 不能释放父池。"""
        dispose = getattr(self, "_dispose_branch", None)
        if dispose is None:
            raise RuntimeError("只能主动关闭 branch 创建的子作用域")
        dispose()
        self._values.clear()
        self._host = None

    def _derive(self, cap_ids, *, branch: bool):
        reg = self._registry
        if reg is None or self._scope is None:
            raise RuntimeError("只有绑定插件的能力池能派生子视图")
        if not all(isinstance(cid, str) and cid for cid in cap_ids):
            raise ValueError("能力 ID 必须是非空字符串")
        with reg._lock:
            self._allowed()
            if self._scope.closed:
                raise self._denied(cap_ids[0] if cap_ids else "")
            for cid in cap_ids:
                if self.status(cid) not in ("available", "unavailable"):
                    raise self._denied(cid)
            # 不走无宿主缓存。即使插件名、入口和 ID 相同，试载、跨入口及运行时作用域也可能不同。
            limit = frozenset(cap_ids)
            scope = self._scope
            if branch:
                from drifox_zero.capabilities.scope import BranchScope

                scope = BranchScope(scope)
                reg._branches.add(scope)
                reg._index_scope(scope)
            child = reg._build_pool_locked(self._surface, self._host, self._plugin, limit, False, scope)
            if branch:
                child._dispose_branch = scope.dispose
            child._limit = limit
            child._allowed_set &= limit
            return child

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        from functools import partial

        from drifox_zero.application import extension

        method = extension("pool." + name)
        if method is None:
            raise AttributeError(name)
        return partial(method, self)

    def activate(self, setup):
        """在试载提交后运行 setup，返回的清理函数随当前作用域结束。"""
        from drifox_zero.capabilities.resources import Activation

        return Activation(self, setup).stop

    def on_dispose(self, callback: Callable[[], object]) -> Callable[[], None]:
        """将同步清理动作绑定到当前插件，返回可提前调用的幂等释放函数。"""
        if self._scope is None:
            raise RuntimeError("只有绑定插件的能力池能登记清理动作")
        return self._scope.on_dispose(callback)

    def enter_context[T](self, manager: AbstractContextManager[T]) -> T:
        """资源的生存期与当前插件或分支一致。"""
        from drifox_zero.capabilities.resources import enter_context

        if self._scope is None or self._scope.closed:
            raise RuntimeError("只有有效的插件作用域能管理资源")
        return enter_context(self.on_dispose, manager)

    def hold_reload(self) -> Callable[[], None]:
        """延后本服务的源码热更新，返回可提前调用的幂等释放函数。"""
        if self._scope is None:
            raise RuntimeError("未绑定服务作用域")
        return self._scope.hold_reload()

    def provide(self, cap_id: str, action: Callable[..., Any]) -> Callable[[], None]:
        """按清单发布本插件的服务，返回可提前撤销的幂等函数。"""
        from drifox_zero.capabilities.services import publish

        return publish(self, {cap_id: action})

    def provide_many(self, actions: Mapping[str, Callable[..., Any]]) -> ServiceGroupHandle:
        """整组校验并一次发布。任一发布许可被撤回时，整组服务随之下线。"""
        from drifox_zero.capabilities.services import publish_group

        if not isinstance(actions, Mapping):
            raise TypeError("需要服务 ID 到操作的映射")
        snapshot = dict(actions)
        if not snapshot:
            raise ValueError("至少需要一个服务")
        return publish_group(self, snapshot)

    def inject(
        self,
        required: Iterable[str],
        setup: Callable[[InjectedCapabilities], Callable[[], object] | None],
        *,
        optional: Iterable[str] = (),
    ) -> InjectionHandle:
        """必需依赖就绪后启动，附带已授权的可用可选项。必需项撤权或卸载时永久停止。"""
        from drifox_zero.capabilities.injection import inject

        return inject(self, required, setup, optional=optional)

    def status(self, cap_id: str) -> str:
        """只查当前可用性和缺失原因，不调用 provider，不产生首次使用审计。"""
        if cap_id in self._allowed():
            return "available"
        if self._scope is not None and self._scope.closed:
            return "disposed"
        spec = catalog.get(cap_id)
        if spec is None:
            return "unknown"
        if self._surface not in spec.surfaces:
            return "unsupported_surface"
        if self._limit is not None and cap_id not in self._limit:
            return "restricted"
        if spec.group == "service" and self._declared is None:
            return "undeclared"
        ungated = self._registry.UNGATED if self._registry is not None else self._ungated
        if self._declared is not None and cap_id not in self._declared and cap_id not in ungated:
            return "undeclared"
        return "unavailable"

    def _denied(self, cap_id: str) -> CapabilityDenied:
        return CapabilityDenied(self._plugin, cap_id, self._declared, reason=self.status(cap_id))

    def require(self, *cap_ids: str) -> dict[str, Any]:
        """先检查所有必需能力，再按需构建，避免缺权限时只初始化一部分。"""
        allowed = self._allowed()
        for cap_id in cap_ids:
            if cap_id not in allowed:
                raise self._denied(cap_id)
        providers = self._providers
        values = {cap_id: self[cap_id] for cap_id in cap_ids}
        if self._registry is not None:
            # 后面的 provider 可能重入宿主，撤销或替换前面取出的值，不能返回混合版本。
            with self._registry._lock:
                allowed = self._allowed()
                for cap_id, value in values.items():
                    if cap_id not in allowed:
                        raise self._denied(cap_id)
                    if (
                        providers.get(cap_id) is not self._providers.get(cap_id)
                        or cap_id not in self._values
                        or self._values[cap_id] is not value
                    ):
                        raise CapabilityDenied(self._plugin, cap_id, self._declared, reason="replaced")
        return values

    def describe(self, cap_id: str) -> dict:
        """只读取契约与本池授权状态。兼容没有声明文档的动态服务。"""
        from .metadata import describe

        return {**describe(cap_id), "id": cap_id, "status": self.status(cap_id)}

    def search(self, query: str, *, limit: int = 12) -> list[dict]:
        from .metadata import search

        return [
            {**item, "status": self.status(item["id"])} for item in search(query, surface=self._surface, limit=limit)
        ]

    def example(self, cap_id: str, operation: str = "") -> str:
        contract = self.describe(cap_id).get("contract", {})
        if operation:
            return contract.get("examples", {}).get(operation, "")
        return contract.get("example", "")

    def names(self) -> List[str]:
        """已放行的能力 ID（审核用）。"""
        return sorted(self._allowed())

    def group(self, group: str) -> Dict[str, Any]:
        ids = [cid for cid in self._allowed() if (spec := catalog.get(cid)) is not None and spec.group == group]
        return self.require(*ids)

    def declared(self) -> Optional[Set[str]]:
        self._allowed()
        return None if self._declared is None else set(self._declared)

    def legacy(self, key: str, cap_id: str) -> Any:
        """取旧服务键的专属实现（无专属实现时回落到能力主实现）。

        同一能力可声明多个旧键，各自保留原调用签名。
        权限判定统一走 cap_id：旧键只是 API 形状，不是权限单位。
        """
        allowed = self._allowed()
        provider = self._legacy_providers.get(key)
        if provider is None:
            # 共享规格只保存已获准的别名。其它能力占用该名称时，不能错误回退到调用方指定的主实现。
            if self._spec is not None:
                binding = self._registry._legacy_entries.get((key, self._surface))
                if binding is not None:
                    raise CapabilityDenied(self._plugin, binding[0], self._declared)
            return self[cap_id] if cap_id in allowed else None
        owner = cap_id
        if isinstance(provider, tuple):
            owner = provider[0]
        if owner != cap_id or owner not in allowed:
            raise CapabilityDenied(self._plugin, owner, self._declared)
        cache_key = f"\x00legacy::{key}"
        if cache_key in self._values:
            return self._values[cache_key]
        return self._materialize(cache_key, cap_id, provider)

    def _allowed(self) -> frozenset[str]:
        reg, scope = self._registry, self._scope
        if reg is None:
            return self._allowed_set
        if scope is not None and scope.closed:
            self._values.clear()
            self._declared = frozenset()
            return frozenset()
        # 绝大部分注册变化只影响其它声明。未命中的池保持无锁读取。
        stale = (
            self._spec.stale
            if self._spec is not None
            else self._surface_version != reg._surface_versions.get(self._surface, 0)
        )
        if stale or (self._grant is not None and self._ceiling is not self._grant.ceiling):
            self._refresh(reg, scope)
        return self._allowed_set

    def _refresh(self, reg, scope) -> None:
        with reg._lock:
            declared = self._declared
            if scope is not None and scope.closed:
                self._values.clear()
                self._allowed_set = frozenset()
                self._declared = frozenset()
                return
            if self._grant is not None and self._grant.ceiling is not None:
                self._ceiling = self._grant.ceiling
                # 旧版无清单的池即使随后补写清单，也不能获得以前没有的插件服务。
                if declared is None:
                    declared = frozenset(cid for cid in self._ceiling if not cid.startswith("service."))
                else:
                    declared = declared & self._ceiling
            spec = reg._spec_locked((self._plugin, self._surface, declared))
            self._surface_version = reg._surface_versions.get(self._surface, 0)
            self._declared = declared
            # 不同声明可共享空实现表。换代依据规格身份，不能漏掉后续新增的提供者。
            if spec is self._spec:
                return
            # 只保留同一次注册的惰性实例，跨池共享的索引本身从不就地修改。
            retained = {}
            for key, value in tuple(self._values.items()):
                if key.startswith("\x00legacy::"):
                    alias = key.removeprefix("\x00legacy::")
                    binding = spec.legacy.get(alias)
                    if binding is self._legacy_providers.get(alias) and binding and binding[0] in spec.allowed:
                        retained[key] = value
                elif key in spec.providers and spec.providers[key] is self._providers.get(key):
                    retained[key] = value
            self._values = retained
            self._providers = spec.providers
            self._ungated = spec.ungated
            self._legacy_providers = spec.legacy
            self._allowed_set = spec.allowed if self._limit is None else spec.allowed & self._limit
            self._spec = spec

    def _call(self, provider: Any, check: Callable[[], None] | None = None) -> Any:
        if provider_arity(provider) >= 2:
            return provider(self._host, PoolContext(self._plugin, self._surface, self._registry, self._scope, check))
        return provider(self._host)

    def _audit(self, cap_id: str) -> None:
        """记审计（去重提到 registry，跨池实例共享）。

        池实例可以有多个（每个 ctx 一个、host 无关调用点共用缓存池），
        "某插件在某 surface 用过某能力"全局只需记一行。
        """
        # 审计按公开能力名去重。局部服务的代号仅参与路由，不能让长寿命的注册表留住租户标签。
        if isinstance(cap_id, catalog.ScopedService):
            cap_id = cap_id.logical
        reg = self._registry
        if reg is not None:
            key = (self._plugin, self._surface, cap_id)
            if key in reg._audited:
                return
            reg._audited.add(key)
        else:
            assert self._audited is not None
            if cap_id in self._audited:
                return
            self._audited.add(cap_id)
        if self._surface == "runtime":
            return  # 进程组装在日志初始化前发生。权限审计保留在 registry._audited。
        spec = catalog.get(cap_id)
        level = spec.level.value if spec else "unknown"
        msg = f"[CapabilityAudit] plugin={self._plugin or '(builtin)'} cap={cap_id} level={level}"
        if spec is not None and spec.level is CapabilityLevel.HIGH:
            logger.warning(msg)
        else:
            logger.info(msg)


_NO_IDS: frozenset[str] = frozenset()
_NO_ALIASES: Mapping[str, Any] = MappingProxyType({})


class _ServiceView(CapabilityPool):
    """独立 Context 的小型服务视图，按入口版本懒刷新，不登记应用级清单缓存。"""

    @classmethod
    def from_services(cls, registry, scope, ids):
        registry._ensure_open()
        scope.has_service_grants = True
        surface = scope.surface
        declared = frozenset(ids)
        providers = {cid: entry for cid in ids if (entry := registry._entries.get((cid, surface))) is not None}
        # 表在锁内新建且只属于当前视图。全部可用时直接复用声明集合，缺项仍须保留以便后续热加载。
        allowed = declared
        if len(providers) != len(declared):
            allowed = frozenset(providers) if providers else _NO_IDS
        return cls(
            plugin=scope.plugin,
            surface=surface,
            host=None,
            registry=registry,
            scope=scope,
            declared=declared,
            ungated=_NO_IDS,
            providers=providers,
            allowed=allowed,
            legacy_providers=_NO_ALIASES,
        )

    def _refresh(self, reg, scope) -> None:
        with reg._lock:
            if scope.closed or self._grant is None or self._grant.ceiling is not None or reg.UNGATED:
                super()._refresh(reg, scope)
                return
            assert self._declared is not None
            providers = {
                cid: entry for cid in self._declared if (entry := reg._entries.get((cid, self._surface))) is not None
            }
            if self._values:
                self._values = {
                    cid: value
                    for cid, value in self._values.items()
                    if cid in providers and providers[cid] is self._providers.get(cid)
                }
            self._providers = providers
            self._allowed_set = frozenset(providers)
            self._surface_version = reg._surface_versions.get(self._surface, 0)
