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
    except (TypeError, ValueError):
        arity = 1
    try:
        provider._cap_arity = arity
    except (AttributeError, TypeError):
        pass
    return arity


class CapabilityDenied(PermissionError):
    """插件未获授权访问某能力。"""

    def __init__(self, plugin: str, cap_id: str, declared: Optional[Set[str]]):
        name = plugin or "(builtin)"
        if declared is None:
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
        declared: Optional[Set[str]],
        providers: Dict[str, Any],
        ungated: Set[str],
        legacy_providers: Optional[Dict[str, Any]] = None,
        registry: Any = None,
    ) -> None:
        self._plugin = plugin or ""
        self._surface = surface
        self._host = host
        self._declared = declared
        self._providers = dict(providers)
        self._ungated = set(ungated)
        self._legacy_providers = dict(legacy_providers or {})
        self._registry = registry
        self._scope = registry.scope_for(self._plugin) if registry is not None and self._plugin else None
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
            raise CapabilityDenied(self._plugin, cap_id, self._declared)
        if cap_id in self._values:
            return self._values[cap_id]
        self._audit(cap_id)
        provider = self._providers.get(cap_id)
        self._values[cap_id] = None if provider is None else self._call(provider)
        return self._values[cap_id]

    # ── 查询辅助 ──

    def on_dispose(self, callback: Callable[[], object]) -> Callable[[], None]:
        """将同步清理动作绑定到当前插件，返回可提前调用的幂等释放函数。"""
        if self._scope is None:
            raise RuntimeError("只有绑定插件的能力池能登记清理动作")
        return self._scope.on_dispose(callback)

    def require(self, *cap_ids: str) -> dict[str, Any]:
        """先检查所有必需能力，再按需构建，避免缺权限时只初始化一部分。"""
        allowed = self._allowed()
        for cap_id in cap_ids:
            if cap_id not in allowed:
                raise CapabilityDenied(self._plugin, cap_id, self._declared)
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
        if cache_key not in self._values:
            self._audit(cap_id)
            self._values[cache_key] = self._call(provider)
        return self._values[cache_key]

    def _allowed(self) -> frozenset[str]:
        reg, scope = self._registry, self._scope
        if reg is None:
            return self._allowed_set
        if scope is not None and scope.closed:
            self._values.clear()
            return frozenset()
        version = reg._surface_versions.get(self._surface, 0)
        changed = scope is not None and scope.policy_version != self._policy_version
        if changed or self._surface_version != version:
            if changed:
                self._policy_version = scope.policy_version
                current = reg.resolve_declared(self._plugin)
                if current is not None:
                    # 旧池只随声明收窄，新增权限必须重新从宿主取池。
                    self._declared = set(current) if self._declared is None else self._declared.intersection(current)
            fresh = reg.build_pool(
                surface=self._surface, plugin=self._plugin, host=self._host, declared=self._declared
            )
            self._values.clear()
            self._providers = fresh._providers
            self._legacy_providers = fresh._legacy_providers
            self._allowed_set = fresh._allowed_set
            self._surface_version = version
        return self._allowed_set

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
