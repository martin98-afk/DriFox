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
from collections.abc import Set as AbstractSet
from contextlib import nullcontext
from functools import partial, wraps
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Set

from loguru import logger

from app.plugins.capabilities import catalog
from app.plugins.contracts.capabilities import CapabilityLevel, PoolContext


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


class CapabilityPool(Mapping):
    """插件能力池视图（dict 风格，只读）。"""

    def __init__(
        self,
        *,
        plugin: str,
        surface: str,
        host: Any,
        declared: Optional[AbstractSet[str]],
        providers: Dict[str, Any],
        ungated: Set[str],
        legacy_providers: Optional[Dict[str, Any]] = None,
        registry: Any = None,
    ) -> None:
        self._plugin = plugin or ""
        self._surface = surface
        self._host = host
        self._declared = None if declared is None else frozenset(declared)
        self._providers = dict(providers)
        self._ungated = set(ungated)
        self._legacy_providers = dict(legacy_providers or {})
        self._registry = registry
        self._scope = registry.scope_for(self._plugin, surface) if registry is not None and self._plugin else None
        self._policy_version = self._scope.policy_version if self._scope else 0
        self._surface_version = registry._surface_versions.get(surface, 0) if registry is not None else 0
        # 优化点 S4：允许集合由 providers 键与 ungated 求并集，构造期只算一次，
        # 冻结成 frozenset 预算。_allowed() 原先每次都 set(providers)|ungated
        # 重分配两个临时集合；这些成员在构造后不再改写，可安全共享只读副本。
        self._allowed_set: frozenset[str] = frozenset(self._providers) | frozenset(self._ungated)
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

    def _materialize(self, key: str, cap_id: str, provider: Any) -> Any:
        self._audit(cap_id)
        value = None if provider is None else self._call(provider)
        # provider 可能重入宿主，或在等待时发生重载。只锁住发布步骤，按本次绑定校验结果。
        with self._registry._lock if self._registry is not None else nullcontext():
            if cap_id not in self._allowed():
                raise self._denied(cap_id)
            if key == cap_id:
                current = self._providers.get(cap_id)
            else:
                current = self._legacy_providers.get(key.removeprefix("\x00legacy::"))
                if isinstance(current, tuple):
                    current = current[1] if current[0] == cap_id else None
            if current is not provider:
                raise CapabilityDenied(self._plugin, cap_id, self._declared, reason="replaced")
            # 绑定工具执行器的能力通常返回 partial，同样需要随作用域失效。
            if self._scope is not None and (
                inspect.isfunction(value)
                or inspect.ismethod(value)
                or inspect.isbuiltin(value)
                or isinstance(value, partial)
            ):
                spec = catalog.get(cap_id)
                if spec is not None and spec.level is CapabilityLevel.HIGH:
                    value = self._guard_function(key, cap_id, provider, value)
            return self._values.setdefault(key, value)

    def _guard_function(self, key: str, cap_id: str, provider, fn):
        """插件可能保存从池中取出的高风险函数。调用时也核对授权，不持有窗口或整个池。"""
        scope, registry = self._scope, self._registry
        assert scope is not None and registry is not None
        plugin, surface = self._plugin, self._surface
        revision = self._policy_version
        generation = self._surface_version
        legacy = key.removeprefix("\x00legacy::") if key != cap_id else ""
        denial = ""

        def check():
            nonlocal revision, generation, denial
            if scope.closed or denial:
                raise CapabilityDenied(plugin, cap_id, set(), reason="disposed" if scope.closed else denial)
            if revision == scope.policy_version and generation == registry._surface_versions.get(surface, 0):
                return
            # 只在清单或所在 surface 变化时重验。锁内不调用插件函数。
            with registry._lock:
                entry = registry._entries.get((cap_id, surface))
                binding = registry._legacy_entries.get((legacy, surface)) if legacy else None
                if scope.closed:
                    denial = "disposed"
                elif entry is None:
                    denial = "unavailable"
                elif legacy and (not binding or binding[0] != cap_id or binding[1] is not provider):
                    denial = "replaced"
                elif not legacy and entry.provider is not provider:
                    denial = "replaced"
                if not denial and revision != scope.policy_version:
                    declared = registry.resolve_declared(plugin)
                    if declared is not None and cap_id not in declared:
                        denial = "undeclared"
                if denial:
                    raise CapabilityDenied(plugin, cap_id, set(), reason=denial)
                generation = registry._surface_versions.get(surface, 0)
                revision = scope.policy_version

        if inspect.iscoroutinefunction(fn):

            @wraps(fn)
            async def invoke_async(*args, **kwargs):
                check()
                return await fn(*args, **kwargs)

            return invoke_async

        @wraps(fn)
        def invoke(*args, **kwargs):
            check()
            return fn(*args, **kwargs)

        return invoke

    # ── 查询辅助 ──

    def on_dispose(self, callback: Callable[[], object]) -> Callable[[], None]:
        """将同步清理动作绑定到当前插件，返回可提前调用的幂等释放函数。"""
        if self._scope is None:
            raise RuntimeError("只有绑定插件的能力池能登记清理动作")
        return self._scope.on_dispose(callback)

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
        return {cap_id: self[cap_id] for cap_id in cap_ids}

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
            owner, provider = provider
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
        version = reg._surface_versions.get(self._surface, 0)
        if self._surface_version != version or (scope is not None and scope.policy_version != self._policy_version):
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
            if scope is not None and scope.policy_version != self._policy_version:
                current = reg.resolve_declared(self._plugin)
                if current is not None:
                    # 旧池只随声明收窄，新增权限必须重新从宿主取池。
                    declared = frozenset(current) if declared is None else frozenset(declared).intersection(current)
            fresh = reg._build_pool_locked(self._surface, self._host, self._plugin, declared, False)
            # 保留未变的惰性实例，避免无关能力更新导致重复构造、重复订阅。
            retained = {}
            for key, value in tuple(self._values.items()):
                if key.startswith("\x00legacy::"):
                    alias = key.removeprefix("\x00legacy::")
                    binding = fresh._legacy_providers.get(alias)
                    if binding is self._legacy_providers.get(alias) and binding and binding[0] in fresh._allowed_set:
                        retained[key] = value
                elif key in fresh._providers and fresh._providers[key] is self._providers.get(key):
                    retained[key] = value
            self._values = retained
            self._declared = declared
            self._providers = fresh._providers
            self._legacy_providers = fresh._legacy_providers
            self._allowed_set = fresh._allowed_set
            self._surface_version = fresh._surface_version
            self._policy_version = fresh._policy_version

    def _call(self, provider: Any) -> Any:
        if provider_arity(provider) >= 2:
            return provider(self._host, PoolContext(self._plugin, self._surface, self._registry))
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
