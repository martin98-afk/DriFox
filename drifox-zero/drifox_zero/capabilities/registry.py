# -*- coding: utf-8 -*-
"""能力注册表 —— provider 注册 + 插件声明解析 + 能力池构建 + 订阅跟踪。

约定：
- 注册表**不持有宿主引用**；host 由 build_pool 传入，池随 ctx 生命周期回收
- 同一能力可分别注册 不同 surface 的实现（键为 (cap_id, surface)）
- provider 签名 (host) 或 (host, PoolContext)；参数个数探测统一在 pool.provider_arity
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from collections.abc import Callable
from contextlib import ExitStack, contextmanager
from pathlib import Path
from threading import RLock, local
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Dict, FrozenSet, List, Optional, Set, Tuple
from weakref import ReferenceType, WeakKeyDictionary, WeakSet, WeakValueDictionary

from drifox_zero.capabilities import catalog
from drifox_zero.capabilities.pool import CapabilityPool, PoolSpec
from drifox_zero.capabilities.scope import PluginScope
from drifox_zero.contracts.capabilities import CapabilityProvider
from drifox_zero.distribution import bundled, primary_surface, runtime_contracts, trusted_path

if TYPE_CHECKING:
    from ..process_pool import ProcessPool

logger = logging.getLogger(__name__)

_UNSET = object()
_CACHE_MAX = 512
_EMPTY_IDS: frozenset[str] = frozenset()
_EMPTY_MAPPING = MappingProxyType({})


def _capability_signature(raw: object) -> tuple[str, ...] | str:
    """只快照不可变的字符串。异常声明保留原来的内容比较，不持有可变元素。"""
    if type(raw) is list:
        snapshot = tuple(raw)
        for cid in snapshot:
            if type(cid) is not str:
                break
        else:
            return snapshot
    return repr(raw)


class _SpecUsers:
    """多数服务只对应一种声明。第二种声明出现时才建立多读者弱索引。"""

    __slots__ = ("_key", "_single", "_many", "__weakref__")

    def __init__(self, key: tuple, spec: PoolSpec):
        self._key = key
        self._single: ReferenceType[PoolSpec] | None = ReferenceType(spec)
        self._many: WeakValueDictionary[tuple, PoolSpec] | None = None

    def add(self, key: tuple, spec: PoolSpec) -> None:
        if self._many is None:
            self._many = WeakValueDictionary()
            if self._single is not None and (first := self._single()) is not None:
                self._many[self._key] = first
            self._key = ()
            self._single = None
        self._many[key] = spec

    def collect_into(self, affected: dict) -> None:
        if self._many is not None:
            affected.update(self._many.items())
        elif self._single is not None and (spec := self._single()) is not None:
            affected[self._key] = spec

    def discard(self, key: tuple) -> None:
        if self._many is not None:
            self._many.pop(key, None)
        elif self._key == key:
            self._single = None

    def __len__(self) -> int:
        if self._many is not None:
            return len(self._many)
        return int(self._single is not None and self._single() is not None)


class _TrialState(local):
    def __init__(self) -> None:
        self.scopes: dict[tuple[str, str], PluginScope] = {}
        self.manager: Any = _UNSET


class _Entry:
    __slots__ = ("provider", "owner", "experimental", "publication", "resolve_service", "direct", "turn_action")

    def __init__(self, provider: CapabilityProvider, owner: str, experimental: bool):
        self.provider = provider
        self.owner = owner
        self.experimental = experimental
        self.publication: ReferenceType | None = None
        self.resolve_service: Callable | None = None
        self.turn_action: Callable | None = None
        self.direct = False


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


class _Subscriptions:
    """按登记顺序逆向卸载。首次单独退订时才建立身份索引，允许同一连接重复登记。"""

    __slots__ = ("ordered", "_index")

    def __init__(self):
        self.ordered: dict[int, tuple[Any, Any]] = {}
        self._index: dict[tuple[int, int], list[int]] | None = None

    def add(self, signal, slot):
        pair = (signal, slot)
        token = id(pair)
        self.ordered[token] = pair
        if self._index is not None:
            self._index.setdefault((id(signal), id(slot)), []).append(token)

    def forget(self, signal, slot):
        if self._index is None:
            self._index = {}
            for token, (s, cb) in self.ordered.items():
                self._index.setdefault((id(s), id(cb)), []).append(token)
        for token in self._index.pop((id(signal), id(slot)), ()):
            del self.ordered[token]


class CapabilityRegistry:
    """能力注册表单例。"""

    _instance: Optional["CapabilityRegistry"] = None
    _instance_lock = RLock()

    # 无权限的元能力：不参与声明裁剪
    UNGATED: Tuple[str, ...] = tuple(sorted(catalog.FLAGS.get("open", ())))

    def __init__(self) -> None:
        # 同步发布 provider、规格和作用域。provider、清理回调及 订阅断连均在锁外执行。
        self._lock = RLock()
        self.process_pool: ProcessPool | None = None
        self._clearing = False
        self._realms = WeakValueDictionary()
        self._listeners: dict[str, dict[object, Any]] = {}
        # 引导就绪只属于当前实例的这次注册，不能跨 clear 或更换单例复用。
        self._bootstrap_token = object()
        self._loading = _TrialState()
        # 候选池只在试载线程解析，但撤权和卸载须能同时触达它们。
        self._trials: set[PluginScope] = set()
        # 各运行时入口的使用期由加载器管理，注册表只负责同步撤权和整插件释放。
        self._runtime_scopes: WeakSet[PluginScope] = WeakSet()
        self._branches: WeakSet[PluginScope] = WeakSet()
        # 常驻、运行时、试载和子作用域共用插件索引。两端都用弱引用，不延长插件寿命。
        self._scope_groups: WeakValueDictionary[str, WeakValueDictionary[int, PluginScope]] = WeakValueDictionary()
        self._memberships: WeakKeyDictionary[PluginScope, WeakValueDictionary] = WeakKeyDictionary()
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
        # 反向索引只存键。重定向时旧实现不被索引持有，撤销和按声明建池无需扫过无关别名。
        self._aliases_by_id: dict[str, set[tuple[str, str]]] = {}
        self._declared_cache: Dict[str, tuple] = {}
        self._plugin_subs: Dict[str, _Subscriptions] = {}
        # host 无关的瞬时池缓存：(plugin, surface, declared 签名) -> pool。
        # 无宿主的调用点每次现建池，若不缓存则重建的池 _audited 恒空
        # → 审计日志每次调用都刷一行（实测 example.read 满屏）。
        self._hostless_pools: Dict[tuple, CapabilityPool] = {}
        # 全局审计去重：(plugin, surface, cap_id) -> 已记过。
        # 池实例可以有多个（每 ctx 一个），"某插件用过某能力"全局只需记一次。
        self._audited: Set[Tuple[str, str, str]] = set()
        # 版本戳通知已发出的池按需刷新。缓存只淘汰能看见变更的规格。
        self._effects: dict[tuple[str, str], dict[Any, None]] = {}
        self._direct_calls: WeakValueDictionary[tuple[str, str], WeakSet] | None = None
        self._entries_version: int = 0
        self._surface_versions: dict[str, int] = {}
        self._pool_specs: OrderedDict[tuple, PoolSpec] = OrderedDict()
        # 只指向有界强缓存中的键。失效一个共享规格时无需遍历两个缓存。
        self._cache_users: dict[tuple, set[tuple]] = {}
        # 反方向按插件清理。与规格缓存共用上限，逐插件卸载时不遍历其它插件的签名。
        self._plugin_specs: dict[str, set[tuple]] = {}
        # 规格被有界缓存淘汰后，插件手里的长寿命池仍须收到撤销。弱索引不延长实现的寿命。
        self._live_specs: WeakValueDictionary[tuple, PoolSpec] = WeakValueDictionary()
        self._service_users: WeakValueDictionary[tuple, _SpecUsers] = WeakValueDictionary()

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

    def _refresh_effects(self, effects, *, immediate=False) -> None:
        if not immediate and len(effects) > 1:
            # 一批宿主能力也可能同时驱动多项派生服务，必须共用同一轮清理和启动队列。
            from drifox_zero.capabilities.injection import refresh_services

            refresh_services(self, effects, withdrawing=True)
            return
        for effect in effects:
            try:
                effect.refresh()
            except Exception:
                # 表已经发布，某个资源断开失败不能使后续订阅错过撤权或换代。
                logger.exception(f"[Capability] {effect.plugin} 更新依赖失败，继续处理其余资源")

    def _remove_alias(self, key: tuple[str, str]) -> None:
        owner, _ = self._legacy_entries.pop(key)
        aliases = self._aliases_by_id[owner]
        aliases.remove(key)
        if not aliases:
            del self._aliases_by_id[owner]

    def _publish_providers(self, batch: _ProviderBatch, before=None, *, replace=False, removed=None) -> dict:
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
            changed: dict[str, set[str]] = {} if removed is None else removed
            effects = {}
            for key, entry in batch.entries.items():
                old = self._entries.get(key)
                if old is entry or (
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
            for key, binding in batch.aliases.items():
                previous = self._legacy_entries.get(key)
                if previous is binding or (
                    not replace and previous and previous[0] == binding[0] and previous[1] is binding[1]
                ):
                    continue
                if previous is not None:
                    # 旧服务键也可建立长期订阅。旧绑定的资源立即复核，未变的主绑定不重启。
                    effects.update(self._effects.get((previous[0], key[1]), {}))
                    changed.setdefault(key[1], set()).add(previous[0])
                    if previous[0] != binding[0]:
                        self._remove_alias(key)
                self._legacy_entries[key] = binding
                self._aliases_by_id.setdefault(binding[0], set()).add(key)
                changed.setdefault(key[1], set()).add(binding[0])
            if changed:
                self._providers_changed(changed, set())
            return effects

    def _retain_factories(self, previous, candidate):
        """仅单独编辑随包入口时保留同一工厂。手动装卸、跨所有者或已撤销的绑定始终换代。"""
        for key, entry in candidate.entries.items():
            prior = previous.entries.get(key)
            if (
                prior is not None
                and self._entries.get(key) is prior
                and (prior.provider is entry.provider or (
                    self.process_pool is not None and self.process_pool.manages(*key)
                    and prior.turn_action is not None and prior.turn_action is entry.turn_action
                ))
                and prior.owner == entry.owner
                and prior.experimental == entry.experimental
            ):
                candidate.entries[key] = prior
        for key, binding in candidate.aliases.items():
            alias = previous.aliases.get(key)
            if (
                alias is not None
                and self._legacy_entries.get(key) is alias
                and alias[0] == binding[0]
                and alias[1] is binding[1]
            ):
                candidate.aliases[key] = alias

    def replace_services(
        self, updates: dict, *, generation: object, cleanup: ExitStack, retain_identical: bool = False
    ) -> None:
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
                    if self.process_pool is not None:
                        for key in candidate.entries.keys() & self.process_pool.remote:
                            del candidate.entries[key]
                    if retain_identical and previous is not None and (group[1] != "runtime" or self.process_pool is not None):
                        self._retain_factories(previous, candidate)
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
            effects = {}
            for key, entry in old.entries.items():
                if self._entries.get(key) is entry and key not in new.entries:
                    del self._entries[key]
                    changed.setdefault(key[1], set()).add(key[0])
                    effects.update(self._effects.get(key, {}))
            for key, binding in old.aliases.items():
                if self._legacy_entries.get(key) is binding and key not in new.aliases:
                    self._remove_alias(key)
                    changed.setdefault(key[1], set()).add(binding[0])
                    effects.update(self._effects.get((binding[0], key[1]), {}))
            for group, candidate in updates.items():
                if candidate is None:
                    self._service_batches.pop(group, None)
                else:
                    self._service_batches[group] = candidate
            effects.update(self._publish_providers(new, replace=True, removed=changed))
            cleanup.callback(refresh_services, self, effects, withdrawing=True)

    def _providers_changed(self, changed: dict[str, set[str]], full: set[str]) -> None:
        """一次提交只失效一次。旧键重定向同时通知原能力和新能力的使用者。"""
        if self._direct_calls:
            from .direct import revoke

            for surface, ids in changed.items():
                for cid in ids:
                    revoke(self._direct_calls.pop((cid, surface), None))
            if full:
                for key in tuple(self._direct_calls):
                    if key[1] in full:
                        revoke(self._direct_calls.pop(key, None))
        self._entries_version += 1
        for surface, ids in changed.items():
            if not ids.isdisjoint(self.UNGATED):
                full.add(surface)
        for surface in full.union(changed):
            self._surface_versions[surface] = self._entries_version
        # 显式声明包含暂时没有实现的能力。兼容池只跟随宿主实现，开放能力仍按入口刷新。
        affected = {}
        if full:
            affected.update((key, spec) for key, spec in self._live_specs.items() if key[0] in full)
        for side, ids in changed.items():
            if side in full:
                continue
            legacy = False
            for cid in ids:
                legacy |= not cid.startswith("service.")
                if (group := self._service_users.get((side, cid))) is not None:
                    group.collect_into(affected)
            if legacy and (spec := self._live_specs.get((side, None))) is not None:
                affected[side, None] = spec
        for key, spec in affected.items():
            if spec.stale:
                continue
            spec.stale = True
            del self._live_specs[key]
            # 闲置旧池可能存活很久。只让新规格参与下一次发布，避免反复遍历已失效的订阅。
            for group in spec.service_groups:
                group.discard(key)
            spec.service_groups = ()
            for sig in tuple(self._cache_users.get(key, ())):
                self._evict_spec(sig)

        # 投递可能同步重入。先发布入口版本并失效旧规格，再让接收者查找或撤销本次绑定。
        if self.process_pool is not None:
            self.process_pool.changed(changed)

    def _evict_spec(self, sig: tuple) -> None:
        self._pool_specs.pop(sig, None)
        self._hostless_pools.pop(sig, None)
        key, plugin = sig[1:], sig[0]
        users = self._cache_users[key]
        users.discard(sig)
        if not users:
            del self._cache_users[key]
        specs = self._plugin_specs[plugin]
        specs.discard(sig)
        if not specs:
            del self._plugin_specs[plugin]

    def _clear_specs(self) -> None:
        self._pool_specs.clear()
        self._hostless_pools.clear()
        self._cache_users.clear()
        self._plugin_specs.clear()

    def unregister(self, cap_id: str, *, surface: Optional[str] = None) -> None:
        with self._lock:
            affected = set()
            # 每个发布过的入口都有版本戳，按入口查键即可覆盖自定义入口和跨入口注册。
            for side in tuple(self._surface_versions) if surface is None else (surface,):
                if self._entries.pop((cap_id, side), None) is not None:
                    affected.add(side)
            for key in tuple(self._aliases_by_id.get(cap_id, ())):
                if surface is None or surface == key[1]:
                    self._remove_alias(key)
                    affected.add(key[1])
            if not affected:
                return
            self._providers_changed({side: {cap_id} for side in affected}, set())
            effects = [effect for side in affected for effect in self._effects.get((cap_id, side), ())]
        self._refresh_effects(effects)

    def _index_scope(self, scope: PluginScope) -> None:
        """在注册表锁内登记。桶只由仍存活的作用域持有，按创建顺序遍历。"""
        group = self._scope_groups.get(scope.plugin)
        if group is None:
            group = self._scope_groups[scope.plugin] = WeakValueDictionary()
        group[scope.generation] = scope
        self._memberships[scope] = group

    def _scopes_for(self, plugin: str | None) -> tuple[PluginScope, ...]:
        """只有 None 表示全量。卸载空名称时不能触及其它插件。"""
        if plugin is None:
            return (*self._scopes.values(), *self._trials, *self._runtime_scopes, *self._branches)
        group = self._scope_groups.get(plugin)
        return tuple(group.values()) if group is not None else ()

    @contextmanager
    def stage_reload(self, plugin: str, cleanup: ExitStack, *, surface: str):
        """注册期间的资源仅对试载线程可见。组件表发布后再切换，失败时只释放候选资源。"""
        from drifox_zero.capabilities.services import prepare_swap

        key = (plugin, surface)
        staged = self._loading.scopes
        if key in staged:
            raise RuntimeError(f"插件 {plugin} 重复进入组件注册")
        candidate = PluginScope(plugin, surface)
        candidate.pending_setups = {}
        with self._lock:
            self._ensure_open()
            staged[key] = candidate
            self._trials.add(candidate)
            self._index_scope(candidate)
            previous = self._scopes.get(key)
        notify = None
        retiring: PluginScope | None = candidate

        def check_trial():
            if candidate.closed or candidate not in self._trials or self._scopes.get(key) is not previous:
                raise RuntimeError(f"插件 {plugin} 试载已失效")

        @contextmanager
        def publish():
            nonlocal retiring, notify
            # 仅覆盖已校验组件表的替换。通知、插件代码和资源回收均在锁外。
            with self._lock:
                check_trial()
                commit = prepare_swap(self, [previous] if previous else [], [candidate])
                yield
                # 组件表替换期间可能同步重入卸载或清空。RLock 只隔离其它线程。
                check_trial()
                notify = commit()
                self._trials.remove(candidate)
                retiring = self._scopes.get(key)
                if retiring is not None:
                    retiring.closed = True
                self._scopes[key] = candidate
                # ExitStack 逆序执行，finally 登记的旧作用域清理先于候选依赖启动。
                cleanup.callback(self._start_published_effects, candidate)
                for sig in self._plugin_specs.get(plugin, ()):
                    if sig[1] == surface:
                        self._hostless_pools.pop(sig, None)

        try:
            yield publish
        finally:
            del staged[key]
            with self._lock:
                self._trials.discard(candidate)
                if retiring is not None:
                    retiring.closed = True
                    cleanup.callback(retiring.close)
                if notify is not None:
                    cleanup.callback(notify)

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
                self._ensure_open()
                scope = self._scopes[plugin, surface] = PluginScope(plugin, surface)
                self._index_scope(scope)
            return scope

    def _ensure_open(self) -> None:
        if self._clearing:
            raise RuntimeError("能力注册表正在清空，不能创建新的插件资源")

    def clear(self) -> None:
        """先整体撤销本代，再在锁外释放资源。清理回调不得把旧插件挂回下一代。"""
        with self._lock:
            if self._clearing:
                return
            scopes = self._scopes_for(None)
            plugins = {scope.plugin for scope in scopes} | set(self._plugin_subs)
            self._clearing = True
            for scope in scopes:
                scope.closed = True
        try:
            for plugin in plugins:
                self.release_plugin(plugin)
        finally:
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
                self._aliases_by_id.clear()
                self._declared_cache.clear()
                self._plugin_subs.clear()
                self._audited.clear()
                self._clear_specs()
                self._clearing = False

    def runtime_snapshot(self, plugin: str = "") -> dict:
        """仅供宿主诊断，返回作用域、任务压力与耗时，不构造实现。"""
        from drifox_zero.application import extension
        from drifox_zero.capabilities import metrics

        snapshot = extension("diagnostics")

        with self._lock:
            live = [s.snapshot() for s in self._scopes_for(plugin or None) if not s.closed]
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
            for scope in self._scopes_for(plugin or None):
                if scope.closed or scope.pending_setups is not None:
                    continue
                bindings.extend(effect.snapshot() for effect in scope.effects if isinstance(effect, _Injection))
        return {"services": services, "bindings": bindings}

    def dependency_impact(self, plugin: str, *, surface: str = "", cap_id: str = "") -> list[dict]:
        """按当前绑定追踪服务换代的传播范围。只沿本次注入实际发布的服务继续，不执行插件。"""
        from collections import Counter, deque

        from drifox_zero.capabilities.injection import _Injection

        edges = Counter()
        with self._lock:
            # 只索引当前代的实际发布。一次建立撤销句柄到导出项的映射，避免在宽依赖图中反复扫描。
            exports = {}
            visited = set()
            for key, entry in self._entries.items():
                if surface and key[1] != surface:
                    continue
                if entry.publication is not None:
                    publication = entry.publication()
                    if publication is None or not publication._live():
                        continue
                    exports.setdefault(publication.dispose, []).append(key)
                if entry.owner == plugin and (not cap_id or key[0] == cap_id):
                    visited.add(key)
            queue = deque((key, 1) for key in visited)
            while queue:
                key, depth = queue.popleft()
                cid, side = key
                entry = self._entries[key]
                for effect in self._effects.get(key, ()):
                    if not isinstance(effect, _Injection) or effect.closed or effect.scope.closed:
                        continue
                    if effect.running or not effect.bindings or (cid, entry) not in effect.bindings:
                        continue
                    edges[depth, entry.owner, cid, side, effect.plugin, cid in effect.required] += 1
                    for target in exports.pop(effect.withdraw, ()):
                        if target not in visited:
                            visited.add(target)
                            queue.append((target, depth + 1))
        return [
            {
                "depth": depth,
                "provider": provider,
                "id": cid,
                "surface": side,
                "consumer": consumer,
                "required": required,
                "bindings": count,
            }
            for (depth, provider, cid, side, consumer, required), count in sorted(edges.items())
        ]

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
        with self._declaration_lock() if plugin and declared is _UNSET else self._lock:
            decl = self.resolve_declared(plugin) if declared is _UNSET else declared
            if surface == "runtime" and plugin in self._runtime_policies and decl is not None:
                # 撤权同样作用于随后重新建立的连接，旧启动清单不能重新授予权限。
                decl = self._runtime_policies[plugin].intersection(decl)
            return self._build_pool_locked(surface, host, plugin, decl, host is None and declared is not _UNSET)

    def cross_surface_pool(self, plugin: str, origin: str, surface: str, host: Any) -> CapabilityPool:
        """SDK 跨入口取值时使用目标 provider，权限和清理仍绑定发起方（含试载）。"""
        with self._declaration_lock() if plugin else self._lock:
            scope = self.scope_for(plugin, origin)
            return self._build_pool_locked(surface, host, plugin, self.resolve_declared(plugin), False, scope)

    def entry_pool(self, scope: PluginScope, plugin: str, host: Any, limit: frozenset[str]) -> CapabilityPool:
        """工具入口只在本代权限与实时清单的交集中取值。公开能力也必须在入口列表内。"""
        with self._declaration_lock():
            self._ensure_open()
            if scope.closed or scope.surface != "tool" or scope.plugin != plugin or not plugin:
                raise PermissionError("工具入口已卸载或来源不符")
            declared = self.resolve_declared(plugin)
            # 入口声明仅收窄授权。尚未完成扫描或缺失插件级声明时，只保留允许的公开能力。
            granted = limit.intersection(declared or ())
            pool = self.runtime_pool(scope, plugin, "tool", host, declared=granted)
            pool._limit = limit
            pool._allowed_set &= limit
            return pool

    def runtime_pool(
        self, scope: PluginScope, plugin: str, surface: str, host: Any, *, declared=_UNSET
    ) -> CapabilityPool:
        """运行时组件沿用清单和 provider，资源与该入口同寿，不能拿到 其他入口的常驻池。"""
        with self._declaration_lock() if plugin and declared is _UNSET else self._lock:
            self._ensure_open()
            if scope.closed or not plugin or plugin != scope.plugin:
                raise PermissionError("运行时组件已卸载或来源不符")
            # 工具的常驻和试载作用域已由插件生命周期托管，不能再次作为独立入口登记。
            if (self._scopes.get((plugin, scope.surface)) is not scope
                    and scope not in self._trials and scope not in self._runtime_scopes):
                self._runtime_scopes.add(scope)
                self._index_scope(scope)
            allowed = self.resolve_declared(plugin) if declared is _UNSET else declared
            return self._build_pool_locked(surface, host, plugin, allowed, False, scope)

    def _build_pool_locked(self, surface, host, plugin, decl, reuse, scope=None) -> CapabilityPool:
        self._ensure_open()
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
        if pool._scope is not None and spec.has_service_grants:
            pool._scope.has_service_grants = True
        if reuse:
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
            # 空表和空集合没有版本状态，大量等待提供者就绪的池可以共享。
            public = frozenset(ungated) if ungated else _EMPTY_IDS
            ids = public.union(allowed) if allowed else public
            providers = MappingProxyType({cid: self._entries[cid, surface] for cid in ids}) if ids else _EMPTY_MAPPING
            aliases = {
                alias[0]: self._legacy_entries[alias]
                for cid in ids
                for alias in self._aliases_by_id.get(cid, ())
                if alias[1] == surface
            }
            spec = PoolSpec(providers, public, MappingProxyType(aliases) if aliases else _EMPTY_MAPPING, ids)
            groups = []
            for cid in declared or ():
                if cid.startswith("service."):
                    spec.has_service_grants = True
                group = self._service_users.get((surface, cid))
                if group is None:
                    group = _SpecUsers(key, spec)
                    self._service_users[surface, cid] = group
                else:
                    group.add(key, spec)
                groups.append(group)
            spec.service_groups = tuple(groups)
            self._live_specs[key] = spec
        if len(self._pool_specs) >= _CACHE_MAX:
            # 缓存满时逐项淘汰。一次新增不能让其余插件的惰性实例同时失效。
            self._evict_spec(next(iter(self._pool_specs)))
        self._plugin_specs.setdefault(sig[0], set()).add(sig)
        self._cache_users.setdefault(key, set()).add(sig)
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

    @contextmanager
    def _declaration_lock(self):
        """先取得管理器，再持锁读清单和发布池。管理器的首次装配也需要注册表锁。"""
        if self._loading.manager is not _UNSET:
            with self._lock:
                yield
            return
        from drifox_zero.manager import get_manager

        while True:
            generation = self._bootstrap_token
            version = self._surface_versions.get("runtime")
            try:
                manager = get_manager()
            except Exception as error:
                logger.warning(f"[CapabilityAudit] 查询插件管理器失败: {error}")
                manager = None
            with self._lock:
                # 引导、重载或清空可能更换了管理器，不能用前一代的授权构造新池。
                if generation is not self._bootstrap_token or version != self._surface_versions.get("runtime"):
                    continue
                self._loading.manager = manager
                try:
                    yield
                finally:
                    self._loading.manager = _UNSET
                return

    def resolve_declared(self, plugin: str, *, runtime: bool = False) -> Optional[FrozenSet[str]]:
        """读插件 manifest 的 capabilities 声明。

        返回 None = 兼容期（未声明且 api_version < 2），放行宿主能力，排除插件服务
        返回集合 = 按清单裁剪（空集即只剩 UNGATED）

        PluginManager 查询异常时沿用上次缓存；无缓存则按最严口径（空清单）
        处理——管理器抖动不该把已声明收紧的插件放大成全量权限。
        """
        if not plugin:
            return None
        if self._loading.manager is _UNSET:
            with self._declaration_lock():
                return self._declared_locked(plugin, runtime)
        return self._declared_locked(plugin, runtime)

    def _declared_locked(self, plugin: str, runtime: bool) -> Optional[FrozenSet[str]]:
        pm = self._loading.manager
        info = None
        query_failed = pm is None
        try:
            if pm is not None:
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
        # 每次建池仍按内存清单内容核实，原地修改立即生效。正常声明无需反复格式化整份列表。
        # 热重载、启停和重扫另由 invalidate_declared 主动失效，不依赖磁盘时间戳。
        content = _capability_signature(raw)
        signature = (str(path), content, manifest.get("api_version"))
        if cached is not None and cached[0] == signature:
            return cached[1]

        if isinstance(raw, list):
            # 与签名使用同一份快照，避免在缓存未命中时重复遍历并拷贝原始声明。
            items = content if isinstance(content, tuple) else [str(x) for x in raw]
            resolved: Optional[FrozenSet[str]] = catalog.expand(items)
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
        from drifox_zero.capabilities.injection import refresh_services
        from drifox_zero.capabilities.services import detach_inactive
        from drifox_zero.distribution import inactive_services, installed, read_system, root

        with self._declaration_lock():
            scopes = self._scopes_for(plugin or None)
            policies = {}
            effects = []
            manifests = bundled()
            targets = (plugin,) if plugin else manifests
            for name in targets:
                if name not in manifests:
                    continue
                try:
                    self._runtime_policies[name] = self.resolve_declared(name, runtime=True) or frozenset()
                except Exception:
                    logger.exception(f"[Capability] {name} 的运行时依赖解析失败，撤回旧授权")
                    self._runtime_policies[name] = frozenset()
            # 对端独有的系统入口不在本机插件索引中。按跨进程绑定时的分发清单复核，
            # 只允许当前可信清单收窄原有声明，不能因入口未加载而撤销整个连接。
            if self.process_pool is not None:
                for name in {s.plugin for s in scopes if s.surface == "runtime"} & inactive_services():
                    try:
                        current = read_system(root() / "plugins" / name).get("capabilities")
                        initial = installed()[name].get("capabilities", ())
                        if not isinstance(current, list) or name in self._service_disabled:
                            current = []
                        self._runtime_policies[name] = frozenset(initial).intersection(current)
                    except (OSError, ValueError, TypeError):
                        logger.exception(f"[Capability] {name} 的远端声明复核失败，撤回旧授权")
                        self._runtime_policies[name] = frozenset()
            for scope in scopes:
                name = scope.plugin
                if scope.closed:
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
            # 所有分支先收窄许可，再统一摘除已失效的服务，避免逐项撤权触发半套重绑。
            withdrawn = detach_inactive(self, scopes)
            if plugin:
                self._declared_cache.pop(plugin, None)
                for key in self._plugin_specs.get(plugin, ()):
                    self._hostless_pools.pop(key, None)
            else:
                self._declared_cache.clear()
                self._clear_specs()
                self._entries_version += 1
        refresh_services(self, withdrawn, withdrawing=True)
        # 显式撤权仍须立即关闭现有订阅，即使当前线程正在推迟新组件的初始化。
        self._refresh_effects(effects, immediate=True)

    # ── 订阅跟踪（stream.subscribe 等需要显式释放的连接） ──

    def track_subscription(self, plugin: str, signal: Any, slot: Any) -> None:
        with self._lock:
            self._ensure_open()
            key = plugin or ""
            group = self._plugin_subs.get(key)
            if group is None:
                group = self._plugin_subs[key] = _Subscriptions()
            group.add(signal, slot)

    def forget_subscription(self, plugin: str, signal: Any, slot: Any) -> None:
        """已在宿主退订，只移除该连接的卸载登记。"""
        with self._lock:
            key = plugin or ""
            pairs = self._plugin_subs.get(key)
            if pairs is None:
                return
            pairs.forget(signal, slot)
            if not pairs.ordered:
                del self._plugin_subs[key]

    def release_plugin(self, plugin: str, *, surface: str | None = None, cleanup: ExitStack | None = None) -> int:
        """按插件或指定 surface 撤销旧池，返回成功断开的订阅数。"""
        with self._lock:
            scopes = []
            if surface is None:
                self._service_scopes.pop(plugin, None)
            # 子作用域跟随父级逆序回收，试载由加载线程自行收尾。空插件名不能扩大为全量释放。
            for scope in self._scopes_for(plugin):
                key = (plugin, scope.surface)
                if (surface is None or surface == scope.surface == "tool") and scope in self._runtime_scopes:
                    self._runtime_scopes.discard(scope)
                elif surface is not None and surface != scope.surface:
                    continue
                elif scope in self._trials:
                    scope.closed = True
                    continue
                elif self._scopes.get(key) is scope:
                    del self._scopes[key]
                else:
                    continue
                scope.closed = True
                scopes.append(scope)
            for sig in tuple(self._plugin_specs.get(plugin, ())):
                if surface is None or sig[1] == surface:
                    self._evict_spec(sig)
            self._declared_cache.pop(plugin, None)
            group = self._plugin_subs.pop(plugin or "", None) if surface in (None, primary_surface()) else None
            pairs = group.ordered.values() if group is not None else ()
            # 组件锁可能延迟清理。先原子撤掉服务表，防止订阅者看到已关闭的残缺版本。
            notify = None
            if any(scope.publications for scope in scopes):
                from drifox_zero.capabilities.services import prepare_swap

                commit = prepare_swap(self, scopes, ())
                notify = commit()
        if notify is not None and cleanup is None:
            notify()
        for scope in scopes:
            if cleanup is None:
                scope.close()
            else:
                cleanup.callback(scope.close)
        if notify is not None and cleanup is not None:
            # ExitStack 逆序执行，先通知下游，再释放上游资源。
            cleanup.callback(notify)
        n = 0
        for signal, slot in reversed(pairs):
            try:
                signal.disconnect(slot)
                n += 1
            except Exception as exc:
                logger.debug(f"[Capability] 插件 {plugin} 断开订阅失败: {exc}")
        return n
