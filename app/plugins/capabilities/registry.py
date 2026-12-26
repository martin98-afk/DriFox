# -*- coding: utf-8 -*-
"""能力注册表 —— provider 注册 + 插件声明解析 + 能力池构建 + 订阅跟踪。

约定：
- 注册表**不持有窗口引用**；host 由 build_pool 传入，池随 ctx 生命周期回收
- 同一能力可分别注册 ui / tool 两个 surface 的实现（键为 (cap_id, surface)）
- provider 签名 (host) 或 (host, PoolContext)；参数个数探测统一在 pool.provider_arity
"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from threading import RLock, local
from weakref import WeakSet
from types import MappingProxyType
from typing import Any, Dict, FrozenSet, List, Optional, Set, Tuple

from loguru import logger

from app.plugins.capabilities import catalog
from app.plugins.capabilities.pool import CapabilityPool, PoolSpec
from app.plugins.capabilities.scope import PluginScope
from app.plugins.contracts.capabilities import CapabilityProvider

_UNSET = object()
_CACHE_MAX = 512


class _ToolTrialState(local):
    def __init__(self) -> None:
        self.scopes: dict[tuple[str, str], PluginScope] = {}


class _Entry:
    __slots__ = ("provider", "owner", "experimental")

    def __init__(self, provider: CapabilityProvider, owner: str, experimental: bool):
        self.provider = provider
        self.owner = owner
        self.experimental = experimental


class CapabilityRegistry:
    """能力注册表单例。"""

    _instance: Optional["CapabilityRegistry"] = None

    # 无权限的元能力：不参与声明裁剪
    UNGATED: Tuple[str, ...] = ("state.kv", "plugin.log")

    def __init__(self) -> None:
        # 同步发布 provider、规格和作用域。provider、清理回调及 Qt 断连均在锁外执行。
        self._lock = RLock()
        self._loading = _ToolTrialState()
        # 候选池只在试载线程解析，但撤权和卸载须能同时触达它们。
        self._tool_trials: set[PluginScope] = set()
        # 各运行时入口的使用期由加载器管理，注册表只负责同步撤权和整插件释放。
        self._runtime_scopes: WeakSet[PluginScope] = WeakSet()
        self._scopes: dict[tuple[str, str], PluginScope] = {}
        self._entries: Dict[Tuple[str, str], _Entry] = {}
        # 旧键具名变体：(legacy_key, surface) -> 有该旧键专属实现的 provider。
        # 一个能力（授权单位）可对应多个语义不同的旧键（API 单位）：
        # 例如 agent.read 同时映射 get_agent_manager（取对象）与 get_agent_prompt
        # （按名取字符串），两者投影若取同一值会直接报错。
        self._legacy_entries: Dict[Tuple[str, str], tuple[str, CapabilityProvider]] = {}
        self._declared_cache: Dict[str, tuple] = {}
        self._plugin_subs: Dict[str, List[Tuple[Any, Any]]] = {}
        # host 无关的瞬时池缓存：(plugin, surface, declared 签名) -> pool。
        # 工具/hook 类调用点每次现建池，若不缓存则重建的池 _audited 恒空
        # → 审计日志每次调用都刷一行（实测 tool.read 满屏）。
        self._hostless_pools: Dict[tuple, CapabilityPool] = {}
        # 全局审计去重：(plugin, surface, cap_id) -> 已记过。
        # 池实例可以有多个（每 ctx 一个），"某插件用过某能力"全局只需记一次。
        self._audited: Set[Tuple[str, str, str]] = set()
        # 版本戳通知已发出的池按需刷新。缓存只淘汰能看见变更的规格。
        self._effects: dict[tuple[str, str], dict[Any, None]] = {}
        self._entries_version: int = 0
        self._surface_versions: dict[str, int] = {}
        self._pool_specs: Dict[tuple, PoolSpec] = {}

    # ── 单例 ──

    @classmethod
    def get_instance(cls) -> "CapabilityRegistry":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        cls._instance = None

    # ── 注册 ──

    @staticmethod
    def _arity(provider: Any) -> int:
        """委托 pool.provider_arity（唯一探测实现，避免两处漂移）。"""
        from app.plugins.capabilities.pool import provider_arity

        return provider_arity(provider)

    def register(
        self,
        cap_id: str,
        provider: CapabilityProvider,
        *,
        surface: str = "ui",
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
        with self._lock:
            key = (cap_id, surface)
            if legacy_key:
                previous = self._legacy_entries.get((legacy_key, surface))
                if previous and previous[0] == cap_id and previous[1] is provider:
                    return
                self._legacy_entries[(legacy_key, surface)] = (cap_id, provider)
                # 旧服务键重新指向其他权限时，旧键的回退行为也会发生变化。
                self._providers_changed({surface})
                return
            entry = self._entries.get(key)
            if entry and entry.provider is provider and entry.owner == owner and entry.experimental == experimental:
                return
            self._entries[key] = _Entry(provider, owner, experimental)
            self._providers_changed({surface}, cap_id)
            effects = tuple(self._effects.get(key, ()))
        for effect in effects:
            effect.refresh()

    def _providers_changed(self, surfaces: set[str], cap_id: str = "") -> None:
        self._entries_version += 1
        for surface in surfaces:
            self._surface_versions[surface] = self._entries_version
        all_grants = not cap_id or cap_id in self.UNGATED
        for cache in (self._hostless_pools, self._pool_specs):
            for key in tuple(cache):
                if key[1] in surfaces and (all_grants or key[2] is None or cap_id in key[2]):
                    cache.pop(key, None)

    def unregister(self, cap_id: str, *, surface: Optional[str] = None) -> None:
        with self._lock:
            affected = set()
            aliases = False
            for key in tuple(self._entries):
                if key[0] == cap_id and (surface is None or surface == key[1]):
                    self._entries.pop(key, None)
                    affected.add(key[1])
            for key, (owner, _) in tuple(self._legacy_entries.items()):
                if owner == cap_id and (surface is None or surface == key[1]):
                    self._legacy_entries.pop(key, None)
                    affected.add(key[1])
                    aliases = True
            self._providers_changed(affected, "" if aliases else cap_id)
            effects = [effect for side in affected for effect in self._effects.get((cap_id, side), ())]
        for effect in effects:
            effect.refresh()

    @contextmanager
    def stage_tool_reload(self, plugin: str, cleanup: ExitStack):
        """注册期间的资源仅对试载线程可见。工具表发布后再切换，失败时只释放候选资源。"""
        key = (plugin, "tool")
        staged = self._loading.scopes
        if key in staged:
            raise RuntimeError(f"插件 {plugin} 重复进入工具注册")
        candidate = staged[key] = PluginScope(plugin)
        candidate.pending_setups = {}
        with self._lock:
            self._tool_trials.add(candidate)
        retiring: PluginScope | None = candidate

        @contextmanager
        def publish():
            nonlocal retiring
            # 仅覆盖已校验工具表的替换。通知、插件代码和资源回收均在锁外。
            with self._lock:
                if candidate.closed or candidate not in self._tool_trials:
                    raise RuntimeError(f"插件 {plugin} 试载已失效")
                yield
                self._tool_trials.remove(candidate)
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
                self._tool_trials.discard(candidate)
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

    def scope_for(self, plugin: str, surface: str = "ui") -> PluginScope:
        """同插件的 UI 和后台工具独立释放，避免改界面中断正在执行的工具。"""
        if candidate := self._loading.scopes.get((plugin, surface)):
            return candidate
        with self._lock:
            scope = self._scopes.get((plugin, surface))
            if scope is None:
                scope = self._scopes[plugin, surface] = PluginScope(plugin)
            return scope

    def clear(self) -> None:
        with self._lock:
            plugins = {name for name, _ in self._scopes} | set(self._plugin_subs)
            plugins.update(scope.plugin for scope in self._tool_trials)
            plugins.update(scope.plugin for scope in self._runtime_scopes)
        for plugin in plugins:
            self.release_plugin(plugin)
        with self._lock:
            self._providers_changed(set(self._surface_versions))
            self._entries.clear()
            self._legacy_entries.clear()
            self._declared_cache.clear()
            self._plugin_subs.clear()
            # S2：三处派生缓存随注册面全清（原实现漏清 _hostless_pools/_audited，
            # 热重载后会残留旧池与旧审计记录），并递增版本戳使 _pool_specs 全失效。
            self._hostless_pools.clear()
            self._audited.clear()
            self._pool_specs.clear()

    def registered(self, surface: Optional[str] = None) -> List[str]:
        with self._lock:
            ids = {k[0] for k in self._entries if surface is None or k[1] == surface}
        return sorted(ids)

    def has(self, cap_id: str, surface: str) -> bool:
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
        显式传 None = 兼容期全量放行；传集合 = 按集合裁剪。
        """
        with self._lock:
            decl = self.resolve_declared(plugin) if declared is _UNSET else declared
            return self._build_pool_locked(surface, host, plugin, decl, host is None and declared is not _UNSET)

    def runtime_pool(self, scope: PluginScope, plugin: str, surface: str, host: Any) -> CapabilityPool:
        """运行时组件沿用清单和 provider，资源与该入口同寿，不能拿到 UI 或工具的常驻池。"""
        with self._lock:
            if scope.closed or not plugin or plugin != scope.plugin:
                raise PermissionError("运行时组件已卸载或来源不符")
            self._runtime_scopes.add(scope)
            return self._build_pool_locked(surface, host, plugin, self.resolve_declared(plugin), False, scope)

    def _build_pool_locked(self, surface, host, plugin, decl, reuse, scope=None) -> CapabilityPool:
        # host 无关的调用（tool/hook/context tier：host=None 且声明显式给出）
        # 走缓存：避免每次调用重建池导致审计日志刷屏。
        # 试载不得从常驻缓存拿到旧池，也不能提前把候选池暴露给并行中的工具。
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
        )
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
        allowed, ungated = self._select(surface, declared)
        ids = frozenset(allowed | ungated)
        # 共享不可变索引，窗口、作用域和惰性值仍逐池绑定。条目本身标识一次注册。
        spec = PoolSpec(
            MappingProxyType({cid: self._entries[cid, surface] for cid in ids}),
            frozenset(ungated),
            MappingProxyType({k: binding for (k, side), binding in self._legacy_entries.items() if side == surface}),
            ids,
        )
        if len(self._pool_specs) >= _CACHE_MAX:
            self._pool_specs.clear()
        self._pool_specs[sig] = spec
        return spec

    def _select(self, surface: str, declared: Optional[FrozenSet[str]]) -> Tuple[Set[str], Set[str]]:
        ungated = {cid for cid in self.UNGATED if (cid, surface) in self._entries}
        if declared is None:
            allowed = {cid for (cid, s) in self._entries if s == surface}
        else:
            allowed = {cid for cid in declared if (cid, surface) in self._entries}
        return allowed - ungated, ungated

    # ── 声明解析 ──

    def resolve_declared(self, plugin: str) -> Optional[FrozenSet[str]]:
        """读插件 manifest 的 capabilities 声明。

        返回 None = 兼容期（未声明且 api_version < 2）→ 全量放行
        返回集合 = 按清单裁剪（空集即只剩 UNGATED）

        PluginManager 查询异常时沿用上次缓存；无缓存则按最严口径（空清单）
        处理——管理器抖动不该把已声明收紧的插件放大成全量权限。
        """
        if not plugin:
            return None
        info = None
        query_failed = False
        try:
            from app.plugins.managers.plugin_manager import PluginManager

            pm = PluginManager.get_instance()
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
        path = getattr(info, "path", "") if info is not None else ""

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
            logger.warning(f"[CapabilityAudit] plugin={plugin} 未声明能力清单，按旧语义全量注入")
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
            scopes = [*self._scopes.values(), *self._tool_trials, *self._runtime_scopes]
            policies = {}
            for scope in scopes:
                name = scope.plugin
                if scope.closed or (plugin and name != plugin):
                    continue
                if name not in policies:
                    self._declared_cache.pop(name, None)
                    try:
                        declared = self.resolve_declared(name)
                        policies[name] = None if declared is None else frozenset(declared)
                    except Exception:
                        logger.exception(f"[Capability] {name} 的授权解析失败，撤回旧授权")
                        policies[name] = frozenset()
                scope.restrict(policies[name])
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
            effects = dict.fromkeys(
                effect for group in self._effects.values() for effect in group if effect.plugin in policies
            )
        for effect in effects:
            effect.refresh()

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
        """按插件或指定 surface 撤销旧池，返回成功断开的 UI 订阅数。"""
        with self._lock:
            scopes = []
            if surface is None:
                for scope in tuple(self._runtime_scopes):
                    if scope.plugin == plugin:
                        self._runtime_scopes.discard(scope)
                        scope.closed = True
                        scopes.append(scope)
            if surface in (None, "tool"):
                for trial in self._tool_trials:
                    if trial.plugin == plugin:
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
            pairs = self._plugin_subs.pop(plugin or "", []) if surface in (None, "ui") else []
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
