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
from collections.abc import Iterable, Set as AbstractSet
from contextlib import nullcontext
from dataclasses import dataclass
from functools import partial, wraps
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Set

from loguru import logger

from app.plugins.capabilities import catalog
from app.plugins.contracts.capabilities import CapabilityLevel, InjectedCapabilities, InjectionHandle, PoolContext


def provider_arity(provider: Any) -> int:
    """provider 接受的定位参数个数（1 = (host)，2 = (host, ctx)）。

    registry 注册时会把结果缓存到 provider._cap_arity；未经过 registry 的
    provider（测试直构、手工创建）在此实时探测，保证两种路径行为一致。
    """
    cached = getattr(provider, "_cap_arity", None)
    if cached is not None:
        return int(cached)
    try:
        params = [
            p
            for p in inspect.signature(provider).parameters.values()
            if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
        ]
        arity = len(params)
    except TypeError, ValueError:
        arity = 1
    try:
        provider._cap_arity = arity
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
            hint = "该能力不支持当前入口，请检查 UI 或工具调用位置"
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
    # 只有显式订阅插件服务的规格才持有反向索引桶，最后一个规格释放时桶随之回收。
    service_groups: tuple = ()


# 这些入口可以建立跨回合的连接或异步工作，旧闭包须随登记失效。
_EVENT_CAPABILITIES = frozenset(
    {
        "input.subscribe",
        "stream.subscribe",
        "stream.errors",
        "session.lifecycle",
        "session.background",
        "ui.events",
        "window.events",
        "conversation.activity",
        "question.control",
        "task.background",
        "task.compute",
    }
)
# 写操作、密钥访问与计费调用即使被旧回调保存也要核对授权。保留现有只读 provider 的对象身份。
_GUARDED_ACTIONS = frozenset(
    {
        "model.complete",
        "session.write",
        "session.invalidate",
        "session.interrupt",
        "session.handoff",
        "session.new",
        "session.send",
        "session.focus",
        "session.persist",
        "input.write",
        "workdir.write",
        "file.open",
        "project.workdir",
        "branch.refresh",
        "tool.unregister",
        "mcp.register",
        "ui.clipboard.write",
        "ui.url.open",
        "ui.settings.open",
        "ui.settings.close",
        "ui.card.show",
        "ui.exclusive",
        "ui.diff.review",
        "ui.artifacts.show",
        "window.workbench",
        "plugin.config.write",
        "command.reload",
        "team.send",
        "secret.read",
        "secret.write",
        "config.write",
    }
)
_GUARDED_FACTORIES = frozenset(
    {
        "tool.inject",
        "plugin.control",
        "team.manage",
        "team.send",
        "ui.events",
        "session.lifecycle",
        "session.background",
    }
)


def _function(value: Any) -> bool:
    return (
        inspect.isfunction(value) or inspect.ismethod(value) or inspect.isbuiltin(value) or isinstance(value, partial)
    )


def _guard_actions(actions: dict, check: Callable[[], None]) -> dict:
    """命令字典可被多个插件共享，保留数据和返回值语义，避免修改原对象。"""
    guarded = {name: _guard_call(fn, check) for name, fn in actions.items() if _function(fn)}
    return {**actions, **guarded} if guarded else actions


def _guard_call(fn, check: Callable[[], None], *, factory: bool = False):
    """检查绑定方法实际被调用的时刻，异步方法在开始 await 时再检查。"""
    if inspect.iscoroutinefunction(fn):

        @wraps(fn)
        async def invoke_async(*args, **kwargs):
            check()
            return await fn(*args, **kwargs)

        return invoke_async

    @wraps(fn)
    def invoke(*args, **kwargs):
        check()
        result = fn(*args, **kwargs)
        if factory:
            if type(result) is dict:
                return _guard_actions(result, check)
            from app.plugins.capabilities.facets import ReadOnlyFacade

            if type(result) is ReadOnlyFacade:
                return result._guarded(lambda method: _guard_call(method, check))
        return result

    return invoke


class CapabilityPool(Mapping):
    """插件能力池视图（dict 风格，只读）。"""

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
        self._audited: Set[str] = set()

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
            or cap_id in _EVENT_CAPABILITIES
            or cap_id in _GUARDED_ACTIONS
            or ((spec := catalog.get(cap_id)) and spec.level is CapabilityLevel.HIGH)
        ):
            check = self._access_check(legacy, cap_id, binding)
        value = None if provider is None else self._call(provider, check)
        # provider 可能重入宿主。发布时核对注册条目，注销再装回同一个函数也属新一代。
        with self._registry._lock if self._registry is not None else nullcontext():
            if cap_id not in self._allowed():
                raise self._denied(cap_id)
            current = self._legacy_providers.get(legacy) if legacy else self._providers.get(cap_id)
            if current is not binding:
                raise CapabilityDenied(self._plugin, cap_id, self._declared, reason="replaced")
            # 后台任务还要在入队与交付时复核，保留其已卸载时的 RuntimeError 契约。
            if check is not None and cap_id != "task.background":
                if _function(value):
                    value = _guard_call(value, check, factory=cap_id in _GUARDED_FACTORIES)
                elif type(value) is dict:
                    value = _guard_actions(value, check)
            return self._values.setdefault(key, value)

    def _access_check(self, legacy: str, cap_id: str, binding) -> Callable[[], None]:
        """已发出的操作也核对其注册和授权，不持有窗口或整个池。"""
        scope, registry, grant = self._scope, self._registry, self._grant
        assert scope is not None and registry is not None and grant is not None
        plugin, surface = self._plugin, self._surface
        generation = self._surface_version

        def check():
            nonlocal generation
            if scope.closed:
                raise CapabilityDenied(plugin, cap_id, set(), reason="disposed")
            if grant.ceiling is not None and cap_id not in grant.ceiling and cap_id not in registry.UNGATED:
                raise CapabilityDenied(plugin, cap_id, set())
            if generation == registry._surface_versions.get(surface, 0):
                return
            with registry._lock:
                entry = registry._entries.get((cap_id, surface))
                current = registry._legacy_entries.get((legacy, surface)) if legacy else entry
                if scope.closed:
                    raise CapabilityDenied(plugin, cap_id, set(), reason="disposed")
                if entry is None:
                    raise CapabilityDenied(plugin, cap_id, set(), reason="unavailable")
                if current is not binding:
                    raise CapabilityDenied(plugin, cap_id, set(), reason="replaced")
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
            from app.plugins.capabilities.resources import bind_owner

            try:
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
                from app.plugins.capabilities.scope import BranchScope

                scope = BranchScope(scope)
                reg._branches.add(scope)
            child = reg._build_pool_locked(self._surface, self._host, self._plugin, limit, False, scope)
            if branch:
                child._dispose_branch = scope.dispose
            child._limit = limit
            child._allowed_set &= limit
            return child

    def session_reader(self, session_id: str, *fields: str) -> Callable[[], dict]:
        """只传递一次绑定的会话读取操作。拒绝后端切换到其它会话和暴露 extras 加载器。"""
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("需要有效的会话 ID")
        if not fields or set(fields) - {"session_id", "name", "messages", "system_prompt"}:
            raise ValueError("需要指定允许读取的会话字段")
        read = self.restrict("session.read")["session.read"]
        sid = session_id.strip()

        def snapshot():
            from copy import deepcopy

            data = read(session_id=sid)
            if data.get("session_id") != sid:
                raise LookupError("目标会话已失效")
            return {key: deepcopy(data[key]) for key in fields if key in data}

        return snapshot

    def activate(self, setup):
        """在试载提交后运行 setup，返回的清理函数随当前作用域结束。"""
        from app.plugins.capabilities.resources import Activation

        return Activation(self, setup).stop

    def connect(self, signal, callback, *, latest=False):
        """托管 Qt 信号，latest=True 时每个事件循环只交付最后一次。"""
        from app.plugins.capabilities.resources import connect

        return connect(self, signal, callback, latest)

    def timer(self, interval_ms: int, callback):
        """主线程创建周期定时器并在作用域结束时停止。"""
        from app.plugins.capabilities.resources import timer

        return timer(self, interval_ms, callback)

    def on_dispose(self, callback: Callable[[], object]) -> Callable[[], None]:
        """将同步清理动作绑定到当前插件，返回可提前调用的幂等释放函数。"""
        if self._scope is None:
            raise RuntimeError("只有绑定插件的能力池能登记清理动作")
        return self._scope.on_dispose(callback)

    def provide(self, cap_id: str, action: Callable[..., Any]) -> Callable[[], None]:
        """按清单发布本插件的服务，返回可提前撤销的幂等函数。"""
        from app.plugins.capabilities.services import publish

        return publish(self, {cap_id: action})

    def inject(
        self,
        required: Iterable[str],
        setup: Callable[[InjectedCapabilities], Callable[[], object] | None],
        *,
        optional: Iterable[str] = (),
    ) -> InjectionHandle:
        """必需依赖就绪后启动，附带已授权的可用可选项。必需项撤权或卸载时永久停止。"""
        from app.plugins.capabilities.injection import inject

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
        values = {cap_id: self[cap_id] for cap_id in cap_ids}
        if self._registry is not None:
            # 后面的 provider 可能重入宿主，撤销或替换前面取出的值，不能返回混合版本。
            with self._registry._lock:
                allowed = self._allowed()
                for cap_id, value in values.items():
                    if cap_id not in allowed:
                        raise self._denied(cap_id)
                    if cap_id not in self._values or self._values[cap_id] is not value:
                        raise CapabilityDenied(self._plugin, cap_id, self._declared, reason="replaced")
        return values

    def names(self) -> List[str]:
        """已放行的能力 ID（审核用）。"""
        return sorted(self._allowed())

    def group(self, group: str) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        for cap_id in self._allowed():
            spec = catalog.get(cap_id)
            if spec is not None and spec.group == group:
                out[cap_id] = self[cap_id]
        return out

    def declared(self) -> Optional[Set[str]]:
        self._allowed()
        return None if self._declared is None else set(self._declared)

    def legacy(self, key: str, cap_id: str) -> Any:
        """取旧服务键的专属实现（无专属实现时回落到能力主实现）。

        一个能力（授权单位）可对应多个语义不同的旧键（API 单位）：例如
        agent.read 同时映射 get_agent_manager（取对象）与 get_agent_prompt
        （按名取字符串）。两者用同一个 provider 会报错，故旧键可注册专属实现。

        权限判定统一走 cap_id：旧键只是 API 形状，不是权限单位。
        """
        allowed = self._allowed()
        provider = self._legacy_providers.get(key)
        if provider is None:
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
            if spec.providers is self._providers:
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
        reg = self._registry
        if reg is not None:
            key = (self._plugin, self._surface, cap_id)
            if key in reg._audited:
                return
            reg._audited.add(key)
            self._audited.add(cap_id)
        elif cap_id in self._audited:
            return
        else:
            self._audited.add(cap_id)
        spec = catalog.get(cap_id)
        level = spec.level.value if spec else "unknown"
        msg = f"[CapabilityAudit] plugin={self._plugin or '(builtin)'} cap={cap_id} level={level}"
        if spec is not None and spec.level is CapabilityLevel.HIGH:
            logger.warning(msg)
        else:
            logger.info(msg)
