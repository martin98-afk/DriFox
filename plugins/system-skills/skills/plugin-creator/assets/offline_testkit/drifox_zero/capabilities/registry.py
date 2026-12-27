# -*- coding: utf-8 -*-
"""能力注册表 —— provider 注册 + 插件声明解析 + 能力池构建 + 订阅跟踪。

约定：
- 注册表**不持有宿主引用**；host 由 build_pool 传入，池随 ctx 生命周期回收
- 同一能力可分别注册 不同 surface 的实现（键为 (cap_id, surface)）
- provider 签名 (host) 或 (host, PoolContext)；参数个数探测统一在 pool.provider_arity
"""

from __future__ import annotations

import logging
from contextlib import ExitStack, contextmanager
from pathlib import Path
from threading import RLock, local
from types import MappingProxyType
from typing import Any, Dict, FrozenSet, List, Optional, Set, Tuple
from weakref import WeakSet, WeakValueDictionary

from drifox_zero.capabilities import catalog
from drifox_zero.capabilities.pool import CapabilityPool, PoolSpec
from drifox_zero.capabilities.scope import PluginScope
from drifox_zero.contracts.capabilities import CapabilityProvider
from drifox_zero.distribution import bundled, primary_surface, runtime_contracts, trusted_path

logger = logging.getLogger(__name__)

_UNSET = object()
_CACHE_MAX = 512


class _TrialState(local):
    def __init__(self) -> None:
        self.scopes: dict[tuple[str, str], PluginScope] = {}


class _Entry:
    __slots__ = ("provider", "owner", "experimental")

    def __init__(self, provider: CapabilityProvider, owner: str, experimental: bool):
        self.provider = provider
        self.owner = owner
        self.experimental = experimental


class _ProviderBatch:
    """只接收注册声明。准备期间不持锁，也不把候选实现发给插件。"""

    def __init__(self) -> None:
        self.entries: dict[tuple[str, str], _Entry] = {}
        self.aliases: dict[tuple[str, str], tuple[str, CapabilityProvider]] = {}

    @staticmethod
    def _arity(provider: Any) -> int:
        """委托 pool.provider_arity（唯一探测实现，避免两处漂移）。"""
        from drifox_zero.capabilities.pool import provider_arity

        return provider_arity(provider)

    def register(
        self,
        cap_id: str,
        provider: CapabilityProvider,
        *,
        surface: str = primary_surface(),
        owner: str = "core",
        experimental: bool = False,
        legacy_key: str = "",
    ) -> None:
        """注册一个能力的 provider 实现。

        未在 catalog 登记的 ID 必须显式 experimental=True，否则抛 KeyError。

        legacy_key: 非空时注册为该旧服务键的**专属**实现（pool.legacy() 取用），
        不影响 pool[cap_id] 的主实现。用于一个能力对应多个语义不同的旧键的场景。
        """
        spec = catalog.get(cap_id)
        if spec is None:
            if not experimental:
                raise KeyError(f"能力 {cap_id} 未在 catalog 登记；确需注册请传 experimental=True")
            logger.warning(f"[CapabilityExperimental] 注册未登记能力 cap={cap_id} owner={owner}")
        self._arity(provider)
        if legacy_key:
            self.aliases[legacy_key, surface] = (cap_id, provider)
        else:
            self.entries[cap_id, surface] = _Entry(provider, owner, experimental)


class CapabilityRegistry:
    """能力注册表单例。"""

    _instance: Optional["CapabilityRegistry"] = None
    _instance_lock = RLock()

    # 无权限的元能力：不参与声明裁剪
    UNGATED: Tuple[str, ...] = tuple(sorted(catalog.FLAGS.get("open", ())))

    def __init__(self) -> None:
        # 同步发布 provider、规格和作用域。provider、清理回调及 订阅断连均在锁外执行。
        self._lock = RLock()
        self._listeners: dict[str, dict[object, Any]] = {}
        # 引导就绪只属于当前实例的这次注册，不能跨 clear 或更换单例复用。
        self._bootstrap_token = object()
        self._loading = _TrialState()
        # 候选池只在试载线程解析，但撤权和卸载须能同时触达它们。
        self._trials: set[PluginScope] = set()
        # 各运行时入口的使用期由加载器管理，注册表只负责同步撤权和整插件释放。
        self._runtime_scopes: WeakSet[PluginScope] = WeakSet()
        self._branches: WeakSet[PluginScope] = WeakSet()
        self._scopes: dict[tuple[str, str], PluginScope] = {}
        self._entries: Dict[Tuple[str, str], _Entry] = {}
        # 按发布实例保存原始登记，卸载只移除仍指向本代的入口与兼容键。
        self._service_batches: dict[tuple[str, str], _ProviderBatch] = {}
        self._service_modules: dict[str, Any] = {}
        self._service_disabled: set[str] = set()
        self._runtime_policies: dict[str, frozenset[str]] = {}
        self._service_scopes: dict[str, PluginScope] = {}
        # 旧键具名变体：(legacy_key, surface) -> 有该旧键专属实现的 provider。
        self._legacy_entries: Dict[Tuple[str, str], tuple[str, CapabilityProvider]] = {}
        self._declared_cache: Dict[str, tuple] = {}
        self._plugin_subs: Dict[str, List[Tuple[Any, Any]]] = {}
        # host 无关的瞬时池缓存：(plugin, surface, declared 签名) -> pool。
        # 无宿主的调用点每次现建池，若不缓存则重建的池 _audited 恒空
        # → 审计日志每次调用都刷一行（实测 example.read 满屏）。
        self._hostless_pools: Dict[tuple, CapabilityPool] = {}
        # 全局审计去重：(plugin, surface, cap_id) -> 已记过。
        # 池实例可以有多个（每 ctx 一个），"某插件用过某能力"全局只需记一次。
        self._audited: Set[Tuple[str, str, str]] = set()
        # 版本戳通知已发出的池按需刷新。缓存只淘汰能看见变更的规格。
        self._effects: dict[tuple[str, str], dict[Any, None]] = {}
        self._entries_version: int = 0
        self._surface_versions: dict[str, int] = {}
        self._pool_specs: Dict[tuple, PoolSpec] = {}
        # 规格被有界缓存淘汰后，插件手里的长寿命池仍须收到撤销。弱索引不延长实现的寿命。
        self._live_specs: WeakValueDictionary[tuple, PoolSpec] = WeakValueDictionary()
        self._service_users: WeakValueDictionary[tuple, WeakValueDictionary] = WeakValueDictionary()

    # ── 单例 ──

    @classmethod
    def get_instance(cls) -> "CapabilityRegistry":
        instance = cls._instance
        if instance is not None:
            return instance
        with cls._instance_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        with cls._instance_lock:
            cls._instance = None

    # ── 注册 ──

    def register(
        self,
        cap_id: str,
        provider: CapabilityProvider,
        *,
        surface: str = primary_surface(),
        owner: str = "core",
        experimental: bool = False,
        legacy_key: str = "",
    ) -> None:
        """注册一个能力的 provider 实现。

        未在 catalog 登记的 ID 必须显式 experimental=True，否则抛 KeyError。

        legacy_key: 非空时注册为该旧服务键的**专属**实现（pool.legacy() 取用），
        不影响 pool[cap_id] 的主实现。用于一个能力对应多个语义不同的旧键的场景。
        """
        batch = _ProviderBatch()
        batch.register(cap_id, provider, surface=surface, owner=owner, experimental=experimental, legacy_key=legacy_key)
        self._refresh_effects(self._publish_providers(batch))

    @contextmanager
    def registration_batch(self, *, cleanup: ExitStack | None = None):
        """一批主实现和旧键一起提交。准备失败或目标被并发修改时，不发布任何候选。"""
        with self._lock:
            before = self._entries.copy(), self._legacy_entries.copy(), self._bootstrap_token
        batch = _ProviderBatch()
        yield batch
        effects = self._publish_providers(batch, before)
        if cleanup is None:
            self._refresh_effects(effects)
        else:
            # 引导期需先发布就绪标志并释放引导锁，再允许回调重入。
            cleanup.callback(self._refresh_effects, effects)

    @staticmethod
    def _refresh_effects(effects) -> None:
        for effect in effects:
            try:
                effect.refresh()
            except Exception:
                # 表已经发布，某个资源断开失败不能使后续订阅错过撤权或换代。
                logger.exception(f"[Capability] {effect.plugin} 更新依赖失败，继续处理其余资源")

    def _publish_providers(self, batch: _ProviderBatch, before=None, *, replace=False) -> dict:
        with self._lock:
            if before is not None:
                if self._bootstrap_token is not before[2]:
                    raise RuntimeError("能力注册表已清空，取消本次注册")
                for updates, current, previous in (
                    (batch.entries, self._entries, before[0]),
                    (batch.aliases, self._legacy_entries, before[1]),
                ):
                    for key in updates:
                        if current.get(key) is not previous.get(key):
                            raise RuntimeError(f"能力 {key} 已被并发修改，取消本次注册")
            changed: dict[str, set[str]] = {}
            effects = {}
            for key, entry in batch.entries.items():
                old = self._entries.get(key)
                if (
                    not replace
                    and old
                    and old.provider is entry.provider
                    and old.owner == entry.owner
                    and old.experimental == entry.experimental
                ):
                    continue
                self._entries[key] = entry
                changed.setdefault(key[1], set()).add(key[0])
                effects.update(self._effects.get(key, {}))
            aliases = set()
            for key, binding in batch.aliases.items():
                previous = self._legacy_entries.get(key)
                if not replace and previous and previous[0] == binding[0] and previous[1] is binding[1]:
                    continue
                if previous is not None:
                    # 旧服务键也可建立长期订阅。旧绑定的资源立即复核，未变的主绑定不重启。
                    effects.update(self._effects.get((previous[0], key[1]), {}))
                self._legacy_entries[key] = binding
                aliases.add(key[1])
            if changed or aliases:
                self._providers_changed(changed, aliases)
            return effects

    def replace_services(self, updates: dict, *, generation: object, cleanup: ExitStack) -> None:
        """同一事务撤销旧版、提交新版。所有依赖在引导锁和注册表锁外看见最终结果。"""
        from drifox_zero.capabilities.injection import refresh_services

        with self._lock:
            if generation is not self._bootstrap_token:
                raise RuntimeError("能力注册表已清空，取消服务发布")
            old = _ProviderBatch()
            new = _ProviderBatch()
            for group, candidate in updates.items():
                previous = self._service_batches.get(group)
                if previous is not None:
                    old.entries.update(previous.entries)
                    old.aliases.update(previous.aliases)
                if candidate is not None:
                    for current, incoming in ((new.entries, candidate.entries), (new.aliases, candidate.aliases)):
                        collision = current.keys() & incoming.keys()
                        if collision:
                            raise ValueError(f"系统插件重复提供服务 {collision}")
                        current.update(incoming)
            for table, before, after in (
                (self._entries, old.entries, new.entries),
                (self._legacy_entries, old.aliases, new.aliases),
            ):
                for key in after:
                    if key in table and table[key] is not before.get(key):
                        raise RuntimeError(f"服务 {key} 已由其他发布者占用")
            changed: dict[str, set[str]] = {}
            aliases: set[str] = set()
            effects = {}
            for key, entry in old.entries.items():
                if self._entries.get(key) is entry and key not in new.entries:
                    del self._entries[key]
                    changed.setdefault(key[1], set()).add(key[0])
                    effects.update(self._effects.get(key, {}))
            for key, binding in old.aliases.items():
                if self._legacy_entries.get(key) is binding and key not in new.aliases:
                    del self._legacy_entries[key]
                    aliases.add(key[1])
                    effects.update(self._effects.get((binding[0], key[1]), {}))
            for group, candidate in updates.items():
                if candidate is None:
                    self._service_batches.pop(group, None)
                else:
                    self._service_batches[group] = candidate
            # 组件换代须更换绑定对象。即使复用同一函数，旧依赖也必须释放。
            effects.update(self._publish_providers(new, replace=True))
            if changed or aliases:
                self._providers_changed(changed, aliases)
            cleanup.callback(refresh_services, self, effects, withdrawing=True)

    def _providers_changed(self, changed: dict[str, set[str]], full: set[str]) -> None:
        """每次提交只扫描一次缓存。旧键重定向会改变回退语义，需要刷新整个对应入口。"""
        self._entries_version += 1
        for surface, ids in changed.items():
            if not ids.isdisjoint(self.UNGATED):
                full.add(surface)
        for surface in full.union(changed):
            self._surface_versions[surface] = self._entries_version
        # 服务 ID 随插件数增长。只遍历订阅该 ID 的规格，包含尚未获得实现的等待方。
        if not full and all(cid.startswith("service.") for ids in changed.values() for cid in ids):
            affected = {}
            for side, ids in changed.items():
                for cid in ids:
                    if group := self._service_users.get((side, cid)):
                        affected.update(group.items())
            candidates = affected.items()
        else:
            candidates = tuple(self._live_specs.items())
        invalidated = False
        for key, spec in candidates:
            if spec.stale:
                continue
            surface, grants = key
            if surface not in full:
                ids = changed.get(surface)
                if not ids:
                    continue
                if grants is None:
                    # 兼容期无清单的池始终看不到插件发布的服务。
                    if all(cid.startswith("service.") for cid in ids):
                        continue
                elif ids.isdisjoint(grants):
                    continue
            spec.stale = True
            invalidated = True
            del self._live_specs[key]
        if invalidated:
            for sig, cached in tuple(self._pool_specs.items()):
                if cached.stale:
                    del self._pool_specs[sig]
            for sig, pool in tuple(self._hostless_pools.items()):
                if pool._spec is not None and pool._spec.stale:
                    del self._hostless_pools[sig]

    def unregister(self, cap_id: str, *, surface: Optional[str] = None) -> None:
        with self._lock:
            affected = set()
            aliases = set()
            for key in tuple(self._entries):
                if key[0] == cap_id and (surface is None or surface == key[1]):
                    self._entries.pop(key, None)
                    affected.add(key[1])
            for key, (owner, _) in tuple(self._legacy_entries.items()):
                if owner == cap_id and (surface is None or surface == key[1]):
                    self._legacy_entries.pop(key, None)
                    affected.add(key[1])
                    aliases.add(key[1])
            if not affected:
                return
            self._providers_changed({side: {cap_id} for side in affected}, aliases)
            effects = [effect for side in affected for effect in self._effects.get((cap_id, side), ())]
        self._refresh_effects(effects)

    @contextmanager
    def stage_reload(self, plugin: str, cleanup: ExitStack, *, surface: str):
        """注册期间的资源仅对试载线程可见。组件表发布后再切换，失败时只释放候选资源。"""
        key = (plugin, surface)
        staged = self._loading.scopes
        if key in staged:
            raise RuntimeError(f"插件 {plugin} 重复进入组件注册")
        candidate = staged[key] = PluginScope(plugin, surface)
        candidate.pending_setups = {}
        with self._lock:
            self._trials.add(candidate)
        retiring: PluginScope | None = candidate

        @contextmanager
        def publish():
            nonlocal retiring
            # 仅覆盖已校验组件表的替换。通知、插件代码和资源回收均在锁外。
            with self._lock:
                if candidate.closed or candidate not in self._trials:
                    raise RuntimeError(f"插件 {plugin} 试载已失效")
                yield
                self._trials.remove(candidate)
                retiring = self._scopes.get(key)
                if retiring is not None:
                    retiring.closed = True
                self._scopes[key] = candidate
                # ExitStack 逆序执行，finally 登记的旧作用域清理先于候选依赖启动。
                cleanup.callback(self._start_published_effects, candidate)
                for sig in tuple(self._hostless_pools):
                    if sig[:2] == key:
                        del self._hostless_pools[sig]

        try:
            yield publish
        finally:
            del staged[key]
            with self._lock:
                self._trials.discard(candidate)
                if retiring is not None:
                    retiring.closed = True
                    cleanup.callback(retiring.close)

    def _start_published_effects(self, scope: PluginScope) -> None:
        with self._lock:
            pending, scope.pending_setups = scope.pending_setups, None
        for start in pending or ():
            try:
                start()
            except Exception:
                logger.exception(f"[Capability] {scope.plugin} 提交后启动依赖失败")

    def scope_for(self, plugin: str, surface: str = primary_surface()) -> PluginScope:
        """同一插件的各入口可独立释放，互不影响。"""
        if candidate := self._loading.scopes.get((plugin, surface)):
            return candidate
        with self._lock:
            scope = self._scopes.get((plugin, surface))
            if scope is None:
                scope = self._scopes[plugin, surface] = PluginScope(plugin, surface)
            return scope

    def clear(self) -> None:
        with self._lock:
            plugins = {name for name, _ in self._scopes} | set(self._plugin_subs)
            plugins.update(scope.plugin for scope in self._trials)
            plugins.update(scope.plugin for scope in self._runtime_scopes)
        for plugin in plugins:
            self.release_plugin(plugin)
        with self._lock:
            self._bootstrap_token = object()
            self._providers_changed({}, set(self._surface_versions))
            self._entries.clear()
            self._service_batches.clear()
            self._service_modules.clear()
            self._service_disabled.clear()
            self._runtime_policies.clear()
            self._service_scopes.clear()
            self._legacy_entries.clear()
            self._declared_cache.clear()
            self._plugin_subs.clear()
            # S2：三处派生缓存随注册面全清（原实现漏清 _hostless_pools/_audited，
            # 热重载后会残留旧池与旧审计记录），并递增版本戳使 _pool_specs 全失效。
            self._hostless_pools.clear()
            self._audited.clear()
            self._pool_specs.clear()

    def runtime_snapshot(self, plugin: str = "") -> dict:
        """仅供宿主诊断，返回作用域、任务压力与耗时，不构造实现。"""
        from drifox_zero.application import extension
        from drifox_zero.capabilities import metrics

        snapshot = extension("diagnostics")

        with self._lock:
            scopes = (*self._scopes.values(), *self._trials, *self._runtime_scopes, *self._branches)
            live = [s.snapshot() for s in scopes if not s.closed and (not plugin or s.plugin == plugin)]
        return {"scopes": live, "tasks": snapshot(plugin) if snapshot else {}, "metrics": metrics.snapshot(plugin)}

    def dependency_snapshot(self, plugin: str = "") -> dict[str, list]:
        """按需取宿主诊断快照，不执行提供者，不泄露宿主、实现、参数和异常内容。"""
        from drifox_zero.capabilities.injection import _Injection

        with self._lock:
            services = [
                {"id": cid, "plugin": entry.owner, "surface": side}
                for (cid, side), entry in self._entries.items()
                if (cid.startswith("service.") or (entry.owner, side) in self._service_batches)
                and (not plugin or plugin == entry.owner)
            ]
            bindings = []
            for scope in (*self._scopes.values(), *self._runtime_scopes, *self._branches):
                if scope.closed or scope.pending_setups is not None or (plugin and scope.plugin != plugin):
                    continue
                bindings.extend(effect.snapshot() for effect in scope.effects if isinstance(effect, _Injection))
        return {"services": services, "bindings": bindings}

    def registered(self, surface: Optional[str] = None) -> List[str]:
        with self._lock:
            ids = {k[0] for k in self._entries if surface is None or k[1] == surface}
        return sorted(ids)

    def has(self, cap_id: str, surface: str) -> bool:
        with self._lock:
            return (cap_id, surface) in self._entries

    # ── 池构建 ──

    def build_pool(
        self,
        *,
        surface: str,
        host: Any,
        plugin: str = "",
        declared: Any = _UNSET,
    ) -> CapabilityPool:
        """构建某插件在某 surface 的能力池视图。

        declared 传 _UNSET（缺省）时按插件 manifest 解析；
        显式传 None 仅放行当前入口的宿主能力。传集合时按集合裁剪。
        """
        with self._lock:
            decl = self.resolve_declared(plugin) if declared is _UNSET else declared
            if surface == "runtime" and plugin in self._runtime_policies and decl is not None:
                # 撤权同样作用于随后重新建立的连接，旧启动清单不能重新授予权限。
                decl = self._runtime_policies[plugin].intersection(decl)
            return self._build_pool_locked(surface, host, plugin, decl, host is None and declared is not _UNSET)

    def cross_surface_pool(self, plugin: str, origin: str, surface: str, host: Any) -> CapabilityPool:
        """SDK 跨入口取值时使用目标 provider，权限和清理仍绑定发起方（含试载）。"""
        with self._lock:
            scope = self.scope_for(plugin, origin)
            return self._build_pool_locked(surface, host, plugin, self.resolve_declared(plugin), False, scope)

    def runtime_pool(
        self, scope: PluginScope, plugin: str, surface: str, host: Any, *, declared=_UNSET
    ) -> CapabilityPool:
        """运行时组件沿用清单和 provider，资源与该入口同寿，不能拿到 其他入口的常驻池。"""
        with self._lock:
            if scope.closed or not plugin or plugin != scope.plugin:
                raise PermissionError("运行时组件已卸载或来源不符")
            self._runtime_scopes.add(scope)
            allowed = self.resolve_declared(plugin) if declared is _UNSET else declared
            return self._build_pool_locked(surface, host, plugin, allowed, False, scope)

    def _build_pool_locked(self, surface, host, plugin, decl, reuse, scope=None) -> CapabilityPool:
        # host 无关的调用（host=None 且声明显式给出）
        # 走缓存：避免每次调用重建池导致审计日志刷屏。
        # 试载不得从常驻缓存拿到旧池，也不能提前把候选池暴露给并行中的调用者。
        if reuse and (plugin, surface) in self._loading.scopes:
            reuse = False
        sig = (plugin, surface, None if decl is None else frozenset(decl))
        if reuse and (cached := self._hostless_pools.get(sig)) is not None:
            return cached
        spec = self._spec_locked(sig)
        pool = CapabilityPool(
            plugin=plugin,
            surface=surface,
            host=host,
            registry=self,
            declared=sig[2],
            providers=spec.providers,
            ungated=spec.ungated,
            legacy_providers=spec.legacy,
            allowed=spec.allowed,
            scope=scope,
            spec=spec,
        )
        if pool._scope is not None and spec.service_groups:
            pool._scope.has_service_grants = True
        if reuse:
            if len(self._hostless_pools) >= _CACHE_MAX:
                self._hostless_pools.clear()
            self._hostless_pools[sig] = pool
        return pool

    def _spec_locked(self, sig: tuple) -> PoolSpec:
        spec = self._pool_specs.get(sig)
        if spec is not None:
            return spec
        _, surface, declared = sig
        key = (surface, declared)
        spec = self._live_specs.get(key)
        if spec is None:
            allowed, ungated = self._select(surface, declared)
            ids = frozenset(allowed | ungated)
            # 只共享不可变索引。宿主、授权、作用域和惰性值仍逐池绑定。
            spec = PoolSpec(
                MappingProxyType({cid: self._entries[cid, surface] for cid in ids}),
                frozenset(ungated),
                MappingProxyType(
                    {k: binding for (k, side), binding in self._legacy_entries.items() if side == surface}
                ),
                ids,
            )
            groups = []
            for cid in declared or ():
                if not cid.startswith("service."):
                    continue
                group = self._service_users.get((surface, cid))
                if group is None:
                    group = WeakValueDictionary()
                    self._service_users[surface, cid] = group
                group[key] = spec
                groups.append(group)
            spec.service_groups = tuple(groups)
            self._live_specs[key] = spec
        if len(self._pool_specs) >= _CACHE_MAX:
            self._pool_specs.clear()
        self._pool_specs[sig] = spec
        return spec

    def _select(self, surface: str, declared: Optional[FrozenSet[str]]) -> Tuple[Set[str], Set[str]]:
        ungated = {cid for cid in self.UNGATED if (cid, surface) in self._entries}
        if declared is None:
            allowed = {cid for cid, s in self._entries if s == surface and not cid.startswith("service.")}
        else:
            allowed = {cid for cid in declared if (cid, surface) in self._entries}
        return allowed - ungated, ungated

    # ── 声明解析 ──

    def resolve_declared(self, plugin: str, *, runtime: bool = False) -> Optional[FrozenSet[str]]:
        """读插件 manifest 的 capabilities 声明。

        返回 None = 兼容期（未声明且 api_version < 2），放行宿主能力，排除插件服务
        返回集合 = 按清单裁剪（空集即只剩 UNGATED）

        PluginManager 查询异常时沿用上次缓存；无缓存则按最严口径（空清单）
        处理——管理器抖动不该把已声明收紧的插件放大成全量权限。
        """
        if not plugin:
            return None
        info = None
        query_failed = False
        try:
            from drifox_zero.manager import get_manager

            pm = get_manager()
            info = pm.get_plugin(plugin)
            # 已建立索引时，已卸载插件不得以“旧版无清单”的身份重新申请权限。
            if info is None and getattr(pm, "is_initialized", lambda: False)() is True:
                self._declared_cache.pop(plugin, None)
                return frozenset()
        except Exception as e:
            query_failed = True
            logger.warning(f"[CapabilityAudit] 查询插件 {plugin} 失败: {e}")
        if getattr(info, "load_blocked", False) is True or getattr(info, "disabled_by_user", False) is True:
            self._declared_cache.pop(plugin, None)
            return frozenset()
        manifest = getattr(info, "manifest", None) or {}
        if info is None and not query_failed:
            # 独立引导／CLI 尚未发现其它插件时，也严格按随包插件的清单裁剪。
            manifest = bundled().get(plugin, {})
        path = getattr(info, "path", "") if info is not None else ""

        # runtime 的 uses 只授予受信目录里的系统服务。不能与 UI 或工具池共用缓存。
        if runtime and plugin in bundled():
            if query_failed or (
                info is not None
                and not (
                    getattr(info, "is_system", False)
                    and path
                    and Path(path).name == plugin
                    and trusted_path(Path(path))
                )
            ):
                return frozenset()
            grants = manifest.get("capabilities")
            if not isinstance(grants, list):
                return frozenset()
            return catalog.expand([str(x) for x in grants]) | runtime_contracts(plugin, manifest)
        cached = self._declared_cache.get(plugin)
        if query_failed:
            return cached[1] if cached is not None else frozenset()

        raw = manifest.get("capabilities")
        if "capabilities" in manifest and not isinstance(raw, list):
            raw = []
        # S1：签名去掉 mtime（原实现每次取用一次 os.stat(path)，实测占取用开销
        # 约 69%）。声明的唯一数据源是 PluginManager 内存里的 manifest dict：
        # 内容变更必改 repr(raw)，磁盘 mtime 在此冗余；变更感知由 S7 在热重载/
        # 启停/rescan 的 diff 点调 invalidate_declared() 主动失效（见
        # plugin_host_service.reload_plugin_subsystems 与 plugin_manager）。
        # 缓存签名仍含声明内容：插件路径可能为空（测试替身 / 无固定目录来源），
        # 只靠 (path,) 会永久命中过期结果。
        signature = (str(path), repr(raw), manifest.get("api_version"))
        if cached is not None and cached[0] == signature:
            return cached[1]

        if isinstance(raw, list):
            resolved: Optional[FrozenSet[str]] = catalog.expand([str(x) for x in raw])
        elif int(manifest.get("api_version") or 1) >= 2:
            resolved = frozenset()
            logger.warning(f"[CapabilityAudit] plugin={plugin} api_version>=2 但未写 capabilities，按空清单处理")
        else:
            resolved = None
            logger.warning(
                f"[CapabilityAudit] plugin={plugin} 未声明能力清单，按旧语义全量注入宿主能力，排除跨插件服务"
            )
        if len(self._declared_cache) >= _CACHE_MAX:
            self._declared_cache.clear()
        self._declared_cache[plugin] = (signature, resolved)
        return resolved

    def invalidate_declared(self, plugin: str = "") -> None:
        """S7 变更感知入口：热重载/启停/rescan 的 diff 点调用。

        plugin 给出 → 只清该插件声明缓存（精细路径）。_pool_specs 键含 declared
        签名，声明不变则旧 spec 仍正确，无需额外失效。
        plugin 为空 → 全量失效：declared/池规格/无 host 特例池三缓存全清并递增
        注册表版本戳（「重载插件」全量语义 / bootstrap 复位配套）。
        """
        with self._lock:
            scopes = [*self._scopes.values(), *self._trials, *self._runtime_scopes, *self._branches]
            policies = {}
            effects = []
            for name in bundled():
                if plugin and name != plugin:
                    continue
                try:
                    self._runtime_policies[name] = self.resolve_declared(name, runtime=True) or frozenset()
                except Exception:
                    logger.exception(f"[Capability] {name} 的运行时依赖解析失败，撤回旧授权")
                    self._runtime_policies[name] = frozenset()
            for scope in scopes:
                name = scope.plugin
                if scope.closed or (plugin and name != plugin):
                    continue
                if scope.surface == "runtime" and name in self._runtime_policies:
                    policy = self._runtime_policies[name]
                else:
                    if name not in policies:
                        self._declared_cache.pop(name, None)
                        try:
                            declared = self.resolve_declared(name)
                            policies[name] = None if declared is None else frozenset(declared)
                        except Exception:
                            logger.exception(f"[Capability] {name} 的授权解析失败，撤回旧授权")
                            policies[name] = frozenset()
                    policy = policies[name]
                if policy is None and scope.has_service_grants:
                    # 切回旧版兼容清单时，仅保留普通能力。显式服务许可必须撤回。
                    policy = frozenset(catalog.CATALOG).union(
                        cid for cid, _ in self._entries if not cid.startswith("service.")
                    )
                scope.restrict(policy)
                # 一个功能可同时依赖多项能力，按本次实例取快照，避免扫描其它插件和重复通知。
                effects.extend(scope.effects)
            if plugin:
                self._declared_cache.pop(plugin, None)
                for key in tuple(self._hostless_pools):
                    if key[0] == plugin:
                        self._hostless_pools.pop(key, None)
            else:
                self._declared_cache.clear()
                self._hostless_pools.clear()
                self._pool_specs.clear()
                self._entries_version += 1
        self._refresh_effects(effects)

    # ── 订阅跟踪（stream.subscribe 等需要显式释放的连接） ──

    def track_subscription(self, plugin: str, signal: Any, slot: Any) -> None:
        with self._lock:
            self._plugin_subs.setdefault(plugin or "", []).append((signal, slot))

    def forget_subscription(self, plugin: str, signal: Any, slot: Any) -> None:
        """已在宿主退订，只移除该连接的卸载登记。"""
        with self._lock:
            key = plugin or ""
            pairs = self._plugin_subs.get(key)
            if pairs is None:
                return
            pairs[:] = [(s, cb) for s, cb in pairs if s is not signal or cb is not slot]
            if not pairs:
                del self._plugin_subs[key]

    def release_plugin(self, plugin: str, *, surface: str | None = None, cleanup: ExitStack | None = None) -> int:
        """按插件或指定 surface 撤销旧池，返回成功断开的订阅数。"""
        with self._lock:
            scopes = []
            if surface is None:
                self._service_scopes.pop(plugin, None)
                for scope in tuple(self._runtime_scopes):
                    if scope.plugin == plugin:
                        self._runtime_scopes.discard(scope)
                        scope.closed = True
                        scopes.append(scope)
            for trial in self._trials:
                if trial.plugin == plugin and surface in (None, trial.surface):
                    trial.closed = True
            for key in tuple(self._scopes):
                if key[0] == plugin and (surface is None or key[1] == surface):
                    scope = self._scopes.pop(key)
                    scope.closed = True
                    scopes.append(scope)
            for cache in (self._hostless_pools, self._pool_specs):
                for key in tuple(cache):
                    if key[0] == plugin and (surface is None or key[1] == surface):
                        del cache[key]
            self._declared_cache.pop(plugin, None)
            pairs = self._plugin_subs.pop(plugin or "", []) if surface in (None, primary_surface()) else []
        for scope in scopes:
            if cleanup is None:
                scope.close()
            else:
                cleanup.callback(scope.close)
        n = 0
        for signal, slot in reversed(pairs):
            try:
                signal.disconnect(slot)
                n += 1
            except Exception as exc:
                logger.debug(f"[Capability] 插件 {plugin} 断开订阅失败: {exc}")
        return n
