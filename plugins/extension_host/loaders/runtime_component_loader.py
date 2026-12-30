# -*- coding: utf-8 -*-
"""运行时组件加载器 — 扫描 plugins/*/{model_adapters,loop_policies,storages,serializers}/*.py
的 register(registry) 入口（与 tools/providers 插件完全对称的约定）。

插件注册代理强制 source="plugin:<name>"（热重载清理依赖）；
user 根可覆盖 system 根同名实现（user > system，对齐 provider_loader）。
"""

from __future__ import annotations

import copy
import fnmatch
import hashlib
import importlib.util
import os
import sys
import threading
import time
from collections import OrderedDict
from contextlib import ExitStack, contextmanager
from pathlib import Path
from types import CodeType
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Set, Tuple
from weakref import ReferenceType, ref

from loguru import logger

from drifox_zero.capabilities.scope import PluginScope
from drifox_zero.loaders._entrypoint import call_entry, execute_entry
from drifox_zero.loaders._source_file import read_source
from .. import dependencies
from . import tool_preflight
from ._roots import (
    _ROOT_KIND_PRIORITY,
    _ROOT_KIND_SYSTEM,
    _ROOT_KIND_USER,
    _is_selected_plugin_dir,
    _plugin_roots,
    _root_kind,
)
from ._roots import _is_plugin_load_blocked as _roots_load_blocked
from ._roots import _ordered_plugin_dirs


def _is_plugin_load_blocked(plugin_name: str) -> bool:
    """P1/P2：检查插件是否被版本/平台门禁拦截（load_blocked）。

    拦截的插件其运行时组件不进 registry——已注册过的会在后续重扫中被清理。
    """
    return _roots_load_blocked(plugin_name, log_tag="[RuntimeLoader]")


def _is_plugin_enabled(plugin_name: str) -> bool:
    """按插件启用状态过滤运行时组件加载（对齐 provider_loader._is_plugin_enabled）。

    统一以 Settings.enabled_plugins 为准。pm 未初始化时（真实启动链中
    drifox_zero 可能在 backend.initialize 之前被导入）直接读 Settings。
    """
    try:
        from ..managers.plugin_manager import PluginManager

        pm = PluginManager.get_instance()
        if pm.is_initialized():
            if not pm.has_plugin(plugin_name):
                return True
            return pm.is_enabled(plugin_name)
        from ..dependencies import base_settings

        cfg = base_settings()
        saved = cfg.enabled_plugins.value or []
        disabled = cfg.disabled_plugins.value or []
        if not saved and not disabled:
            return True
        return plugin_name in saved
    except Exception as e:
        logger.warning(f"[RuntimeLoader] 启用状态检查失败，默认加载 {plugin_name}: {e}")
        return True


def _is_component_enabled(plugin_name: str, component: str) -> bool:
    """按组件级禁用集过滤运行时组件加载（D9：插件内部子项开关）

    与 _is_plugin_enabled 同源策略：pm 已初始化时走 pm（带进程内缓存），
    否则直接读 Settings（导入期可用）。检查失败一律默认加载——
    宁可多加载，也不要静默吞掉插件功能。
    """
    try:
        from ..managers.plugin_manager import PluginManager

        pm = PluginManager.get_instance()
        if pm.is_initialized():
            if not pm.has_plugin(plugin_name):
                return True
            return pm.is_component_enabled(plugin_name, component)
        from ..dependencies import base_settings

        cfg = base_settings()
        return f"{plugin_name}:{component}" not in set(cfg.disabled_plugin_components.value or [])
    except Exception as e:
        logger.warning(f"[RuntimeLoader] 组件启停检查失败，默认加载 {plugin_name}: {e}")
        return True


def _is_item_enabled(plugin_name: str, component: str, item_id: str) -> bool:
    """按细项级禁用集过滤单个组件实现的注册（D10）

    语义同 _is_component_enabled，粒度到 item id（如某个 model_adapter 的 id）。
    """
    try:
        from ..managers.plugin_manager import PluginManager

        pm = PluginManager.get_instance()
        if pm.is_initialized():
            if not pm.has_plugin(plugin_name):
                return True
            return pm.is_item_enabled(plugin_name, component, item_id)
        from ..dependencies import base_settings

        cfg = base_settings()
        disabled = set(cfg.disabled_plugin_components.value or [])
        if f"{plugin_name}:{component}" in disabled:
            return False
        return f"{plugin_name}:{component}:{item_id}" not in disabled
    except Exception as e:
        logger.warning(f"[RuntimeLoader] 细项启停检查失败，默认加载 {plugin_name}:{component}:{item_id} ({e})")
        return True


# 只复用本进程编译的代码。不能缓存权限判定、模块、对象或注册回调。
# 同组件其它入口仍要重新执行，保留注册顺序、撤权和用户覆盖语义。
_code_lock = threading.Lock()
_recent_code: OrderedDict[Path, tuple[bytes, CodeType]] = OrderedDict()


def _runtime_code(path: Path, digest: bytes, size: int, prepared: CodeType | None, compile_input) -> CodeType:
    if prepared is None:
        with _code_lock:
            cached = _recent_code.get(path)
            if cached is not None and cached[0] == digest:
                _recent_code.move_to_end(path)
                return cached[1]
    code = prepared if prepared is not None else compile(compile_input, str(path), "exec")
    if 4096 <= size <= 128 * 1024:
        with _code_lock:
            _recent_code[path] = (digest, code)
            _recent_code.move_to_end(path)
            if len(_recent_code) > 16:
                _recent_code.popitem(last=False)
    return code


def _entry_paths(directory: Path) -> tuple[Path, ...]:
    if directory.is_symlink():
        raise PermissionError(f"运行时组件目录不能是链接 {directory.name}")
    try:
        # glob 会吞掉权限等读取错误，不能因此把仍在工作的入口当成已删除。
        # 先按平台的文件名规则筛选，只为入口构建 Path。排序仍由 Path 决定，
        # 保持同名注册时的优先顺序；试载和发布前复核各自读取当下的目录。
        names = fnmatch.filter(os.listdir(directory), "*.py")
        return tuple(sorted(directory / name for name in names if not name.startswith("_")))
    except FileNotFoundError:
        return ()


class _Offer(NamedTuple):
    plugin: str
    kind: str
    ids: frozenset[str]
    module: str


class _RegistryProxy:
    """注册代理 — 强制 source + 跨根覆盖规则（user > system，对齐 provider_loader）

    插件代码的 `register(registry)` 收到的是本代理而非裸 registry：
    - source 强制为 `plugin:<plugin_name>`（热重载清理依赖）
    - 跨根覆盖规则（root_kind 优先级）：
        * 同 kind：已被同根其他插件占用时跳过（先注册者优先）
        * 跨 kind：本 proxy 优先级高 → 覆盖（更新 occupied + registry.register）
        * 跨 kind：本 proxy 优先级低 → 跳过（防低等级覆盖高等级）
    """

    def __init__(
        self,
        registry,
        plugin_name: str,
        kind: str,
        occupied: Dict[str, str],
        lock: threading.Lock,
        component: str = "",
    ):
        object.__setattr__(self, "_registry", registry)
        object.__setattr__(self, "_source", f"plugin:{plugin_name}")
        object.__setattr__(self, "_plugin_name", plugin_name)
        object.__setattr__(self, "_component", component)
        object.__setattr__(self, "_kind", kind)
        object.__setattr__(self, "_occupied", occupied)  # id -> kind
        object.__setattr__(self, "_lock", lock)
        # 本次 register 成功占据（含覆盖）的 item id 集——loader 用于精准卸载时
        # 释放 _occupied 条目（否则低等级根恢复扫描会被残留占用挡住）
        object.__setattr__(self, "_occupied_items", set())
        object.__setattr__(self, "_offered_items", {})

    def __getattr__(self, name: str) -> Any:
        if (self._component, name) in {
            ("context_tiers", "register_tier"), ("budget_resolvers", "register_budget_resolver"),
        }:
            return self.register
        return getattr(self._registry, name)

    def register(self, item, source: str = "") -> None:
        item_id = getattr(item, "id", None)
        # D10 细项级停用：单个实现被关掉时直接跳过注册（不占用 id 槽位，
        # 低优先级根的同类实现因此有机会补位）
        if item_id is not None and self._component:
            if not _is_item_enabled(self._plugin_name, self._component, item_id):
                logger.debug(f"[RuntimeLoader] {item_id} 细项已停用，跳过注册")
                return
        if item_id is not None:
            self._offered_items.setdefault(item_id, item)
            with self._lock:
                held = self._occupied.get(item_id)
                if held is not None:
                    if held == self._kind:
                        logger.debug(f"[RuntimeLoader] {item_id} 已被同根实现占用，跳过覆盖")
                        return
                    held_pri = _ROOT_KIND_PRIORITY.get(held, 0)
                    self_pri = _ROOT_KIND_PRIORITY.get(self._kind, 0)
                    if self_pri <= held_pri:
                        logger.debug(
                            f"[RuntimeLoader] {item_id} 已被高/同优先级根占用"
                            f"（held={held}, self={self._kind}），跳过覆盖"
                        )
                        return
                self._occupied[item_id] = self._kind
                self._occupied_items.add(item_id)
        self._registry.register(item, source=self._source)


def _same_registry_state(left, right) -> bool:
    # 注册项可能是按值比较的 dataclass。换代必须按对象身份判定。
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(value is right[key] for key, value in left.items())
    return left == right


def _copy_registry(registry):
    """保留实现对象身份，只复制注册表拥有的容器。"""
    with registry._lock:
        before = {key: copy.copy(getattr(registry, key)) for key in registry.reload_fields}
        staged = copy.copy(registry)
        staged._lock = threading.Lock()
        for key, value in before.items():
            setattr(staged, key, copy.copy(value))
    return before, staged


def _publish_registry(registry, before, staged) -> bool:
    # 共享表的另一组件可能同时重载。只发布本次变更的字段。
    changed = [key for key, value in before.items() if not _same_registry_state(getattr(staged, key), value)]
    with registry._lock:
        if any(not _same_registry_state(getattr(registry, key), before[key]) for key in changed):
            return False
        if changed:
            from drifox_zero import turns

            turns.preserve_registry(registry, registry.reload_fields)
        for key in changed:
            setattr(registry, key, getattr(staged, key))
        return True


class RuntimeComponentLoader:
    """一类运行时组件的扫描+注册+清理器（watcher 轮询复用 tools/providers 模式）"""

    def __init__(
        self,
        comp_dir: str,
        registry,
        register_attr: str = "register",
        unregister_attr: Optional[str] = None,
    ):
        self._comp_dir = comp_dir
        self._registry = registry
        self._register_attr = register_attr
        self._unregister_attr = unregister_attr or {
            "context_tiers": "unregister_tiers",
            "budget_resolvers": "unregister_resolvers",
        }.get(comp_dir, "unregister_source")
        self._occupied: Dict[str, str] = {}
        self._sources: Set[str] = set()
        self._lock = threading.Lock()
        # 精准卸载状态：source -> 占据的 item id 集（_occupied 反向索引）
        self._occupied_by_source: Dict[str, Set[str]] = {}
        # source -> root kind（磁盘目录被移走后仍能判定优先级，用于覆盖恢复）
        self._source_kind: Dict[str, str] = {}
        # 最近一次 scan_roots 的扫描根（精准方法复用；未扫过时回退全局根）
        self._scan_roots_cache: Optional[List[Path]] = None
        # scan_roots 整体互斥：防并发 scan 双重 unregister / 重复注册
        # （对齐 ProviderWatcher.scan_now 的 _scan_lock 模式）
        self._scan_lock = threading.Lock()
        self._module_journal: Optional[dict] = None
        self._trial_owners: set[str] | None = None
        self._trial_sources: dict[Path, bytes] = {}
        self._trial_dirs: dict[Path, tuple[Path, ...]] = {}
        # 记录曾尝试注册的实现（含被高优先级根遮蔽者）。恢复时只执行确有空缺的文件。
        self._offers: dict[Path, _Offer] = {}
        self._modules: dict[str, dict[str, Any]] = {}
        self._scope_changes: dict[PluginScope, tuple[str, Any]] | None = None

    @contextmanager
    def _scope_session(self, cleanup: ExitStack):
        """扫描锁内确定最终归属，锁外先逆序清理旧模块，再按注册顺序启动新依赖。"""
        from drifox_zero.capabilities.registry import CapabilityRegistry

        changes = self._scope_changes = {}
        try:
            yield
        finally:
            self._scope_changes = None
            retired = []
            published = []
            for scope, (key, module) in changes.items():
                if self._modules.get(scope.plugin, {}).get(key) is not module:
                    scope.closed = True
                    retired.append(scope)
                elif scope.pending_setups is not None:
                    published.append(scope)
            for scope in reversed(published):
                cleanup.callback(CapabilityRegistry.get_instance()._start_published_effects, scope)
            for scope in retired:
                cleanup.callback(scope.close)

    def _track_module(self, key: str, module) -> None:
        if self._scope_changes is not None and module is not None:
            self._scope_changes[module.__drifox_runtime_scope__] = (key, module)

    def scan_roots(self, roots: Optional[List[Path]] = None) -> Set[str]:
        """全量重扫（幂等，整体持锁）：先注销 loader 记录过的 plugin:* 来源，再按 root 顺序注册。

        与 ProviderWatcher.scan_now 同构：清理 → 注册 全程在 _scan_lock 内串行执行。
        """
        roots = roots if roots is not None else _plugin_roots()
        unregister = getattr(self._registry, self._unregister_attr)
        with ExitStack() as cleanup, self._scan_lock, self._scope_session(cleanup):
            self._scan_roots_cache = list(roots)
            # 1) 清理上一次扫描记录过的 plugin:* 来源
            sources = set(self._sources)
            self._sources.clear()
            self._occupied.clear()
            self._occupied_by_source.clear()
            self._source_kind.clear()
            self._offers.clear()
            for owner in tuple(self._modules):
                self._purge_plugin_modules(owner)
            for s in sources:
                unregister(s)
            # 2) 全量重扫注册
            from ..managers.plugin_manager import PluginManager

            pm = PluginManager.get_instance()
            aliases = {}
            if pm.is_initialized():
                for group in getattr(pm, "_discovery_candidates", {}).values():
                    aliases.update({info.path: info.name for info in group.values() if info.path.name != info.name})
                aliases.update({info.path: info.name for info in pm.list_plugins() if info.path.name != info.name})
            loaded: Set[str] = set()
            for root in roots:
                kind = _root_kind(root)
                if not root.is_dir():
                    continue
                for plugin_dir in _ordered_plugin_dirs(root):
                    # 大多数插件没有当前组件。先用原生路径检查，按需创建 Path，仍逐次检查链接。
                    component_path = os.path.join(plugin_dir, self._comp_dir)
                    if not os.path.isdir(component_path):
                        continue
                    comp = Path(component_path)
                    if comp.is_symlink():
                        continue
                    name = aliases.get(plugin_dir, plugin_dir.name)
                    if not self._selected(plugin_dir, name) or not self._enabled(name):
                        continue
                    try:
                        entries = _entry_paths(comp)
                    except OSError as exc:
                        logger.warning(f"[RuntimeLoader] 跳过不可读的组件目录 {comp}: {exc}")
                        continue
                    for py in entries:
                        if self._load_module(py, name, kind):
                            loaded.add(name)
            return loaded

    def _enabled(self, name: str) -> bool:
        return (
            _is_plugin_enabled(name)
            and _is_component_enabled(name, self._comp_dir)
            and not _is_plugin_load_blocked(name)
        )

    @staticmethod
    def _selected(directory: Path, name: str) -> bool:
        if directory.name == name:
            return _is_selected_plugin_dir(directory)
        from ..managers.plugin_manager import PluginManager

        selected = PluginManager.get_instance().get_plugin(name)
        return selected is not None and selected.path == directory

    def restore_missing_adapters(self) -> None:
        """直接注册的临时适配器移除后，复用仍生效的入口，不在预热快路径重新导入。"""
        restore = getattr(self._registry, "restore_missing_adapter", None)
        if restore is None or not self._scan_lock.acquire(blocking=False):
            return
        try:
            missing = self._occupied.keys() - self._registry.adapters().keys()
            if not missing:
                return
            for path, (name, kind, ids, key) in self._offers.items():
                source = f"plugin:{name}"
                owned = ids.intersection(missing, self._occupied_by_source.get(source, ()))
                if not owned:
                    continue
                module = self._modules.get(name, {}).get(key)
                if module is None or sys.modules.get(key) is not module or module.__drifox_runtime_scope__.closed:
                    continue
                if not path.is_file() or not self._selected(path.parent.parent, name) or not self._enabled(name):
                    continue
                for item_id in owned:
                    item = module.__drifox_runtime_items__.get(item_id)
                    if self._occupied.get(item_id) != kind or getattr(item, "id", None) != item_id:
                        continue
                    if _is_item_enabled(name, self._comp_dir, item_id):
                        restore(item_id, item, source)
                        missing.discard(item_id)
                if not missing:
                    return
        finally:
            self._scan_lock.release()

    def _detach_owner(self, name: str) -> None:
        """试载只复制要写的内层容器。跨根覆盖或恢复也可能写到目标之外的来源。"""
        if self._trial_owners is None or name in self._trial_owners:
            return
        self._trial_owners.add(name)
        if name in self._modules:
            self._modules[name] = self._modules[name].copy()
        source = f"plugin:{name}"
        if source in self._occupied_by_source:
            self._occupied_by_source[source] = self._occupied_by_source[source].copy()

    def _restore_displaced(self, rank: int, removed: set[str]) -> None:
        """新实现仍提供的 ID 无需恢复。跳过未被覆盖的插件及不再生效的来源。"""
        missing = removed.difference(self._occupied)
        if not rank or not missing:
            return
        for path, (name, kind, ids, key) in tuple(self._offers.items()):
            if _ROOT_KIND_PRIORITY.get(kind, 0) >= rank or missing.isdisjoint(ids):
                continue
            if path.is_file() and self._selected(path.parent.parent, name) and self._enabled(name):
                current = self._modules.get(name, {}).get(key)
                if current is None:
                    self._load_module(path, name, kind)
                else:
                    # 同入口仍有生效的其他项，复用该次注册的对象，避免它们的能力随重新执行而失效。
                    proxy = _RegistryProxy(self._registry, name, kind, self._occupied, self._lock, self._comp_dir)
                    for item_id, item in current.__drifox_runtime_items__.items():
                        if item_id in missing and getattr(item, "id", None) == item_id:
                            proxy.register(item)
                    self._detach_owner(name)
                    self._occupied_by_source[f"plugin:{name}"].update(proxy._occupied_items)
                missing.difference_update(self._occupied)
                if not missing:
                    return

    def _unload_source(self, plugin_name: str) -> set[str]:
        """低优先级来源也可能仍记着旧 ID，不能因此删除当前高优先级实现的占位。"""
        source = f"plugin:{plugin_name}"
        kind = self._source_kind.pop(source, None)
        items = self._occupied_by_source.pop(source, set())
        released = {item for item in items if self._occupied.get(item) == kind}
        for item in released:
            self._occupied.pop(item, None)
        paths = [path for path, offer in self._offers.items() if offer.plugin == plugin_name and offer.kind == kind]
        for path in paths:
            del self._offers[path]
        from drifox_zero import turns

        for table in turns.snapshots(self._registry):
            getattr(table, self._unregister_attr)(source)
        unregister = getattr(self._registry, self._unregister_attr)
        unregister(source)
        self._sources.discard(source)
        return released

    def unload_plugin(self, plugin_name: str) -> None:
        """精准卸载单个插件的运行时组件（删除/禁用路径），不波及他插件

        与 scan_roots 的区别：scan_roots 先注销全部 plugin:* 来源再全量重注册，
        会波及 system 等无关插件。本方法只注销目标插件来源，并对更低等级根
        按上次记录的入口恢复被其覆盖的同名组件。
        """
        with ExitStack() as cleanup, self._scan_lock, self._scope_session(cleanup):
            # 先捕获来源等级（_unload_source 会清除 _source_kind 记录）
            removed_rank = _ROOT_KIND_PRIORITY.get(self._source_kind.get(f"plugin:{plugin_name}", "system"), 0)
            removed_items = self._unload_source(plugin_name)
            if removed_items:
                logger.info(f"[RuntimeLoader] 注销插件组件: {plugin_name}（{len(removed_items)} 项）")
            # 摘除该组件的插件模块引用（与 tools/providers 对齐）：reload_plugin 靠
            # _load_module 内部 pop+exec 自然换新，但删除/禁用路径不再加载——不 pop
            # 则旧模块（含模块级单例/QThread/定时器）永久驻留在 sys.modules。
            self._purge_plugin_modules(plugin_name)
            self._restore_displaced(removed_rank, removed_items)

    def _purge_plugin_modules(self, plugin_name: str) -> int:
        """仅摘除本加载器登记且仍指向原对象的模块，卸载时不遍历整个解释器。"""
        return sum(self._drop_module(name, module) for name, module in self._modules.pop(plugin_name, {}).items())

    def _drop_module(self, key: str, module) -> bool:
        self._track_module(key, module)
        if sys.modules.get(key) is not module:
            return False
        if self._module_journal is not None:
            self._module_journal.setdefault(key, module)
        del sys.modules[key]
        return True

    def _retire_shadowed(self, offer: _Offer) -> None:
        """完整被遮蔽的入口只保留路径与 ID，避免在后台持续拥有能力。"""
        modules = self._modules.get(offer.plugin)
        if not modules or offer.module not in modules or not offer.ids:
            return
        owned = self._occupied_by_source[f"plugin:{offer.plugin}"]
        if not any(item in owned and self._occupied.get(item) == offer.kind for item in offer.ids):
            self._detach_owner(offer.plugin)
            self._drop_module(offer.module, self._modules[offer.plugin].pop(offer.module))

    def reload_plugin(self, plugin_name: str) -> bool:
        """在私有注册表中执行整组 register，成功后在读者共用的锁内发布。"""
        if not plugin_name or Path(plugin_name).name != plugin_name or plugin_name in (".", "..") or "\\" in plugin_name:
            return False
        with ExitStack() as cleanup, self._scan_lock, self._scope_session(cleanup):
            registry = self._registry
            before, staged_registry = _copy_registry(registry)
            staged = RuntimeComponentLoader(self._comp_dir, staged_registry, self._register_attr, self._unregister_attr)
            staged._scan_roots_cache = self._scan_roots_cache
            staged._sources = self._sources.copy()
            staged._source_kind = self._source_kind.copy()
            staged._occupied = self._occupied.copy()
            # 整个试载持有 _scan_lock。目标来源先从外层表移除，邻居在首次写入前分离。
            staged._trial_owners = set()
            staged._occupied_by_source = self._occupied_by_source.copy()
            staged._module_journal = {}
            staged._scope_changes = self._scope_changes
            staged._offers = self._offers.copy()
            staged._modules = self._modules.copy()
            from ..managers.plugin_manager import PluginManager

            pm = PluginManager.get_instance()
            selected = pm.get_plugin(plugin_name) if pm.is_initialized() else None
            try:
                if not staged._reload_into_registry(plugin_name):
                    return False
                # 临时卸载会触发注册表兜底。原实现仍在且作用域未变时，保留用户的显式选择。
                active = before.get("_active")
                if isinstance(active, dict):
                    for scope, key in active.items():
                        policy = staged_registry._policies.get(key)
                        if policy and key in before["_policies"] and policy[2] == before["_policies"][key][2]:
                            staged_registry.set_active(key, scope)
                elif isinstance(active, str):
                    staged_registry.set_active(active)
                # register 可运行任意同步回调。发布前重读整组入口，不能混用前后两次保存。
                if not staged._trial_current(pm, plugin_name, selected):
                    logger.warning(f"[RuntimeLoader] 试载期间入口或清单已变化，保留当前版本: {plugin_name}")
                    return False
                if not _publish_registry(registry, before, staged_registry):
                    logger.warning(f"[RuntimeLoader] 注册表已变化，保留当前版本: {plugin_name}")
                    return False
                self._sources = staged._sources
                self._source_kind = staged._source_kind
                self._occupied = staged._occupied
                self._occupied_by_source = staged._occupied_by_source
                self._offers = staged._offers
                self._modules = staged._modules
                staged._module_journal.clear()
                return True
            finally:
                for name, previous in staged._module_journal.items():
                    current = sys.modules.get(name)
                    if current is not None and not any(
                        key == name and obj is current for key, obj in (staged._scope_changes or {}).values()
                    ):
                        # 该槽位已由其他加载器接管，回滚不能覆写新对象。
                        continue
                    if previous is None:
                        sys.modules.pop(name, None)
                    else:
                        sys.modules[name] = previous

    def _trial_current(self, pm, name, selected) -> bool:
        if selected is not None:
            if self._trial_dirs:
                if not pm.component_is_current(selected, self._comp_dir):
                    return False
            elif pm.get_plugin(name) is not selected or (
                getattr(selected, "_manifest_revision", None) and not selected.manifest_matches_disk()
            ):
                return False
        try:
            if any(_entry_paths(directory) != paths for directory, paths in self._trial_dirs.items()):
                return False
            return all(
                not path.parent.is_symlink() and hashlib.sha256(read_source(path)).digest() == digest
                for path, digest in self._trial_sources.items()
            )
        except OSError:
            return False

    def _reload_into_registry(self, plugin_name: str) -> bool:
        assert self._module_journal is not None
        source = f"plugin:{plugin_name}"
        removed_rank = _ROOT_KIND_PRIORITY.get(self._source_kind.get(source, "system"), 0)
        removed = self._unload_source(plugin_name)
        self._purge_plugin_modules(plugin_name)
        if self._enabled(plugin_name):
            from ..managers.plugin_manager import PluginManager

            pm = PluginManager.get_instance()
            selected = pm.get_plugin(plugin_name) if pm.is_initialized() else None
            for root in self._scan_roots_cache or _plugin_roots():
                directory = selected.path if selected else root / plugin_name
                if directory.parent != root and directory.parent.resolve() != root.resolve():
                    continue
                if not self._selected(directory, plugin_name):
                    continue
                component = directory / self._comp_dir
                try:
                    paths = self._trial_dirs[component] = _entry_paths(component)
                except OSError:
                    return False
                if not paths:
                    continue
                # 与全量扫描一致，同一个根内的所有入口共用来源等级。
                kind = _root_kind(root)
                for py in paths:
                    if not self._load_module(py, plugin_name, kind):
                        return False
        self._restore_displaced(removed_rank, removed)
        return True

    def _load_module(self, py: Path, plugin_name: str, kind: str) -> bool:
        # P5/P1b：exec 前 AST 聚合门（parse-once）——sys.modules 声明式放行判定
        # + register 入口检查 + 危险 import 审计，共享单次 ast.parse（原为 3 次）。
        # require_register=True 强制 register 入口。
        try:
            if py.parent.is_symlink():
                raise PermissionError("不能通过链接读取运行时入口")
            raw = read_source(py)
            digest = hashlib.sha256(raw).digest()
            source = tool_preflight.decode_entry(raw)
            if self._module_journal is not None:
                self._trial_sources[py] = digest
        except (OSError, UnicodeDecodeError) as e:
            logger.warning(f"[RuntimeLoader] 读取 {py} 失败: {e}")
            return False
        from drifox_zero.loaders._ast_guard import guard_plugin_source

        # 声明式放行：与 ui loader（ui_plugin_registry）同口径——插件在 plugin.json
        # 声明的 module_prefixes 允许注册自有共享模块；历史缺口：此处漏传 →
        # 摘除（热重载 purge 按声明）与放行不对称，重载后共享模块进不了 sys.modules。
        from drifox_zero.contracts.manifest_schema import host_module_prefixes

        from ..managers.plugin_manager import PluginManager

        pm = PluginManager.get_instance()
        selected = pm.get_plugin(plugin_name) if self._module_journal is not None and pm.is_initialized() else None
        try:
            prefixes = host_module_prefixes(py.parent.parent, selected)
        except PermissionError as exc:
            logger.warning("[RuntimeLoader] 跳过 {}: {}", py, exc)
            return False
        prepared = tool_preflight.take_code(py, source)
        guard, compile_input = guard_plugin_source(
            source,
            py,
            require_register=True,
            component=f"RuntimeLoader:{self._comp_dir}",
            allowed_sys_modules=prefixes,
            plugin_dir=py.parent.parent,
        )
        if guard.syntax_error or guard.rejected_writes or not guard.has_register:
            # 拒载原因已由聚合门输出 warning
            return False
        if guard.dangerous_imports:
            # A4：危险 import 审计（仅日志告警，不拒载）——对齐 tool loader 审计口径。
            _audit_detail = "; ".join(f"line {ln}: {sym}" for ln, sym in guard.dangerous_imports)
            logger.warning(
                f"[RuntimeLoader] [AST审计] 插件 {plugin_name} {self._comp_dir} 组件含模块级危险 import"
                f"（已放行，仅告警）: {_audit_detail} ({py}) kind={kind}"
            )
        # a/b_c.py 与 a_b/c.py 的历史模块名相同，备用名也要核对归属。
        base = mod_name = f"drifox_rt_{self._comp_dir}_{plugin_name}_{py.stem}"
        mod = None
        try:
            code = _runtime_code(py, digest, len(raw), prepared, compile_input)
            del compile_input, raw
            if selected is not None and (
                selected.path != py.parent.parent or not pm.component_is_current(selected, self._comp_dir)
            ):
                logger.warning(f"[RuntimeLoader] 执行前发现插件状态或清单变化，跳过 {py}")
                return False
            suffix = 0
            owned = self._modules.get(plugin_name, {})
            while mod_name in sys.modules and (mod_name not in owned or sys.modules[mod_name] is not owned[mod_name]):
                suffix += 1
                mod_name = f"{base}@{len(plugin_name)}.{suffix}"
            if self._module_journal is not None:
                self._module_journal.setdefault(mod_name, sys.modules.get(mod_name))
            spec = importlib.util.spec_from_file_location(mod_name, py)
            if spec is None or spec.loader is None:
                return False
            mod = importlib.util.module_from_spec(spec)
            scope = PluginScope(plugin_name)
            if self._scope_changes is not None:
                scope.pending_setups = {}
            mod.__dict__["__drifox_runtime_scope__"] = scope
            mod.__dict__["__drifox_runtime_owner__"] = plugin_name
            self._track_module(mod_name, mod)
            sys.modules[mod_name] = mod
            from .legacy_sdk import bind_imports

            bind_imports(mod, py.parent.parent)
            execute_entry(code, mod)
            register = getattr(mod, "register", None)
            if not callable(register):
                logger.warning(f"[RuntimeLoader] {py} 缺少 register(registry)，跳过")
                if sys.modules.get(mod_name) is mod:
                    del sys.modules[mod_name]
                return False
            # 定向重载已有整组私有表。冷启动及恢复被遮蔽项须隔离单个入口，失败后仍可继续扫描。
            trial = (self._module_journal is None or py in self._offers) and hasattr(self._registry, "reload_fields")
            before, target = _copy_registry(self._registry) if trial else (None, self._registry)
            occupied = self._occupied.copy() if trial else self._occupied
            proxy = _RegistryProxy(target, plugin_name, kind, occupied, self._lock, component=self._comp_dir)
            call_entry(register, proxy)
            if scope.closed or sys.modules.get(mod_name) is not mod:
                raise RuntimeError("入口已在注册期间卸载或被替换")
            if trial:
                if not _publish_registry(self._registry, before, target):
                    raise RuntimeError("注册表在试载期间已变化")
                self._occupied = occupied
            # 注册成功（即使代理内部跳过）即记录 source，便于下次重扫清理
            with self._lock:
                self._detach_owner(plugin_name)
                modules = self._modules.setdefault(plugin_name, {})
                self._track_module(mod_name, modules.get(mod_name))
                modules[mod_name] = mod
                offer = self._offers[py] = _Offer(plugin_name, kind, frozenset(proxy._offered_items), mod_name)
                retain = len(offer.ids) > 1 or hasattr(self._registry, "restore_missing_adapter")
                mod.__dict__["__drifox_runtime_items__"] = proxy._offered_items if retain else {}
                self._sources.add(f"plugin:{plugin_name}")
                self._occupied_by_source.setdefault(f"plugin:{plugin_name}", set()).update(proxy._occupied_items)
                self._source_kind[f"plugin:{plugin_name}"] = kind
                if not proxy._occupied_items:
                    self._retire_shadowed(offer)
                elif kind == _ROOT_KIND_USER:
                    for other in self._offers.values():
                        if other.plugin == plugin_name or other.kind == kind:
                            continue
                        if not other.ids.isdisjoint(proxy._occupied_items):
                            self._retire_shadowed(other)
            return True
        except Exception as e:
            logger.error(f"[RuntimeLoader] 加载 {py} 失败: {e}")
            if mod is not None and sys.modules.get(mod_name) is mod:
                del sys.modules[mod_name]
            return False


class _RuntimeWatcher:
    """轻量轮询 watcher（签名集变更触发 scan_roots 全量重扫）"""

    def __init__(self, loader: RuntimeComponentLoader, name: str):
        self._loader = loader
        self._name = name
        self._sigs: Dict[Path, Tuple[float, int]] = {}
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def _snapshot(self) -> Dict[Path, Tuple[float, int]]:
        sigs: Dict[Path, Tuple[float, int]] = {}
        for root in _plugin_roots():
            if not root.is_dir():
                continue
            for plugin_dir in root.iterdir():
                comp = plugin_dir / self._loader._comp_dir
                if comp.is_dir():
                    for py in comp.glob("*.py"):
                        try:
                            st = py.stat()
                            sigs[py] = (st.st_mtime, st.st_size)
                        except OSError:
                            pass
        return sigs

    def scan_now(self) -> None:
        self._loader.scan_roots()
        # 常规启动由 watchfiles 接管，只有轮询线程会消费这份磁盘快照。
        if self._thread is not None:
            self._sigs = self._snapshot()

    def unload_plugin(self, plugin_name: str) -> None:
        """精准卸载单插件（透传 loader，不触发全量重扫）"""
        self._loader.unload_plugin(plugin_name)

    def reload_plugin(self, plugin_name: str) -> bool:
        """精准重载单插件，并向宿主返回注册结果。"""
        return self._loader.reload_plugin(plugin_name)

    def _loop(self) -> None:
        while not self._stop.wait(5.0):
            try:
                new_sigs = self._snapshot()
                if new_sigs == self._sigs:
                    continue
                # 精准重扫：按快照 diff 识别变更文件所属插件，逐个精准重载/卸载，
                # 不再全量注销+重注册全部插件（避免「改一个插件波及全部同类组件」）
                old_paths = set(self._sigs)
                new_paths = set(new_sigs)
                changed_plugins: Set[str] = set()
                removed_paths = old_paths - new_paths
                for p in removed_paths:
                    name = self._plugin_name_of(p)
                    if name:
                        changed_plugins.add(name)
                for p in old_paths & new_paths:
                    if self._sigs[p] != new_sigs[p]:
                        name = self._plugin_name_of(p)
                        if name:
                            changed_plugins.add(name)
                for p in new_paths - old_paths:
                    name = self._plugin_name_of(p)
                    if name:
                        changed_plugins.add(name)
                for name in changed_plugins:
                    # 插件目录仍存在 → 精准重载；已删除 → 精准卸载
                    if any((Path(root) / name).is_dir() for root in _plugin_roots()):
                        self._loader.reload_plugin(name)
                    else:
                        self._loader.unload_plugin(name)
                    logger.info(f"[RuntimeWatcher:{self._name}] 精准重载插件 {name}")
                self._sigs = new_sigs
            except Exception as e:
                logger.warning(f"[RuntimeWatcher:{self._name}] 轮询异常: {e}")

    @staticmethod
    def _plugin_name_of(py_path: Path) -> str:
        """从快照路径提取插件名（结构：<root>/<plugin>/<comp_dir>/*.py）"""
        try:
            parts = Path(py_path).parts
            return parts[-3] if len(parts) >= 3 else ""
        except Exception:
            return ""

    def start(self) -> None:
        """[已退役] 轮询线程不再启动。

        runtime 组件（model_adapters/storages/serializers 等）变更改由 backend
        watchfiles 主链驱动：kernel KNOWN_COMPONENTS 已含全部组件目录名 →
        _identify_all_components_from_changes 识别 → builtin_reloaders._reload_*
        调 ensure_*_watcher().reload_plugin/unload_plugin 精准处理。本方法保留
        是为向后兼容旧调用点，空转即可。scan_now() 语义不变。

        退役原因（原双通道）：轮询线程与主链双通道重载同一变更（主链重载不
        更新 _sigs，轮询 ≤5s 后 snapshot diff 再重载第二遍），且线程常驻无
        stop 出口。对齐 provider_loader.ProviderWatcher.start() 退役先例。
        """
        return


_adapters_loader: Optional[RuntimeComponentLoader] = None
_loop_loader: Optional[RuntimeComponentLoader] = None
_hook_loader: Optional[RuntimeComponentLoader] = None
_storage_loader: Optional[RuntimeComponentLoader] = None
_serializer_loader: Optional[RuntimeComponentLoader] = None
_gateway_loader: Optional[RuntimeComponentLoader] = None
_transport_loader: Optional[RuntimeComponentLoader] = None
_stream_sink_loader: Optional[RuntimeComponentLoader] = None
_engine_loader: Optional[RuntimeComponentLoader] = None
_context_tier_loader: Optional[RuntimeComponentLoader] = None
_budget_resolver_loader: Optional[RuntimeComponentLoader] = None
# warmup 幂等守卫：4 个调用点（插件宿主延迟队列 + 三处冷启动防御）都会进来，
# 首轮之后是 11 次全量 scan_roots 的纯浪费（实测每轮 ~460ms）。
# 锁内置位、锁外执行——scan_roots 自带 _scan_lock，持本锁调用会与
# ensure_*_watcher 的 _watchers_lock 形成嵌套（watcher 内也调 scan_roots）。
_warmup_component_stamps: Dict[str, ReferenceType[RuntimeComponentLoader]] = {}  # 旧实例释放后 id 可复用
# perf: (#6b) 组件扫描完成事件：预热线程后台扫、装载段主线程等（wait_done=True）。
# Event 化顺带修复旧竞态：旧实现主线程拿到 stamp（幂等命中）即返回 None，
# 可能后台扫描未完成、registry 还是空的，主线程拿空 registry 继续跑
_warmup_component_done: Dict[str, threading.Event] = {}
_warmup_once_lock = threading.Lock()
_adapters_watcher: Optional[_RuntimeWatcher] = None
_loop_watcher: Optional[_RuntimeWatcher] = None
_hook_watcher: Optional[_RuntimeWatcher] = None
_storage_watcher: Optional[_RuntimeWatcher] = None
_serializer_watcher: Optional[_RuntimeWatcher] = None
_gateway_watcher: Optional[_RuntimeWatcher] = None
_transport_watcher: Optional[_RuntimeWatcher] = None
_stream_sink_watcher: Optional[_RuntimeWatcher] = None
_engine_watcher: Optional[_RuntimeWatcher] = None
_context_watcher: Optional[_RuntimeWatcher] = None
_watchers_lock = threading.Lock()


# 注册表由提供插件发布。单例被替换后，下次扫描必须重新绑定，不能沿用旧账本。
_LOADER_SPECS: dict[str, tuple[str, Callable[[], Any]]] = {
    "model_adapters": ("_adapters_loader", lambda: dependencies.model_adapter_registry.ModelAdapterRegistry.get_instance()),
    "loop_policies": ("_loop_loader", lambda: dependencies.loop_policy_registry.LoopPolicyRegistry.get_instance()),
    "hook_policies": ("_hook_loader", lambda: dependencies.hook_policy_registry.HookPolicyRegistry.get_instance()),
    "storages": ("_storage_loader", lambda: dependencies.storage_storage_registry.StorageRegistry.get_instance()),
    "serializers": ("_serializer_loader", lambda: dependencies.serializer_registry.SerializerRegistry.get_instance()),
    "transports": ("_transport_loader", lambda: dependencies.transport_registry.TransportRegistry.get_instance()),
    "stream_sinks": ("_stream_sink_loader", lambda: dependencies.stream_sink_registry.StreamSinkRegistry.get_instance()),
    "gateways": ("_gateway_loader", lambda: dependencies.gateway_platform_registry.GatewayPlatformRegistry.get_instance()),
    "agent_runtimes": ("_agent_runtime_loader", lambda: dependencies.agent_runtimes.AgentRuntimeRegistry.get_instance()),
    "engines": ("_engine_loader", lambda: dependencies.engine_registry.EngineRegistry.get_instance()),
    "context_tiers": ("_context_tier_loader", lambda: dependencies.context_policy_registry.ContextPolicyRegistry.get_instance()),
    "budget_resolvers": ("_budget_resolver_loader", lambda: dependencies.context_policy_registry.ContextPolicyRegistry.get_instance()),
}


def _make_adapters_loader() -> RuntimeComponentLoader:
    return RuntimeComponentLoader("model_adapters", _LOADER_SPECS["model_adapters"][1]())


def _make_loop_loader() -> RuntimeComponentLoader:
    return RuntimeComponentLoader("loop_policies", _LOADER_SPECS["loop_policies"][1]())


def _make_hook_loader() -> RuntimeComponentLoader:
    return RuntimeComponentLoader("hook_policies", _LOADER_SPECS["hook_policies"][1]())


def _make_storage_loader() -> RuntimeComponentLoader:
    return RuntimeComponentLoader("storages", _LOADER_SPECS["storages"][1]())


def _make_serializer_loader() -> RuntimeComponentLoader:
    return RuntimeComponentLoader("serializers", _LOADER_SPECS["serializers"][1]())


def _make_transport_loader() -> RuntimeComponentLoader:
    return RuntimeComponentLoader("transports", _LOADER_SPECS["transports"][1]())


def _make_stream_sink_loader() -> RuntimeComponentLoader:
    return RuntimeComponentLoader("stream_sinks", _LOADER_SPECS["stream_sinks"][1]())


def _make_gateway_loader() -> RuntimeComponentLoader:
    return RuntimeComponentLoader("gateways", _LOADER_SPECS["gateways"][1]())


def _make_engine_loader() -> RuntimeComponentLoader:
    return RuntimeComponentLoader("engines", _LOADER_SPECS["engines"][1]())


def _make_context_tier_loader() -> RuntimeComponentLoader:
    return RuntimeComponentLoader("context_tiers", _LOADER_SPECS["context_tiers"][1]())


def _make_budget_resolver_loader() -> RuntimeComponentLoader:
    return RuntimeComponentLoader("budget_resolvers", _LOADER_SPECS["budget_resolvers"][1]())


# _persistent_loader 的 check-then-act 互斥锁（#29 问题 1）：
# 无锁时两线程并发可各自构造 loader 实例，后写者覆盖前写者 → 前一实例的
# _sources/_occupied_by_source 账本分裂（确定性复现过）。锁只包 check-then-act
# 段，不含调用方拿到 loader 后的 scan_roots——后者有自己的 _scan_lock，
# 嵌套进本锁会引入锁序问题。
_persistent_loader_lock = threading.Lock()


def _persistent_loader(comp_dir: str) -> "RuntimeComponentLoader":
    """取（或惰性造）某组件的模块级持久 loader，registry 单例被替换时自动重建。

    与 ``_make_X_loader() or 缓存`` 的差别仅在「registry identity 变了就丢弃旧 loader」：
    旧 loader 的 _occupied/_sources 记录属于废弃 registry，继续复用会让新单例扫出空表。
    """
    attr, get_registry = _LOADER_SPECS[comp_dir]
    current = get_registry()
    with _persistent_loader_lock:
        existing = globals().get(attr)
        if existing is not None and existing._registry is current:
            return existing
        loader = RuntimeComponentLoader(comp_dir, current)
        globals()[attr] = loader
        return loader


def _ensure_runtime_watcher(component: str, watcher_attr: str) -> _RuntimeWatcher:
    with _watchers_lock:
        loader = _persistent_loader(component)
        watcher = globals()[watcher_attr]
        if watcher is None or watcher._loader is not loader:
            watcher = _RuntimeWatcher(loader, component)
            if loader._scan_roots_cache is None:
                watcher.scan_now()
            globals()[watcher_attr] = watcher
        return watcher


def ensure_model_adapter_watcher() -> _RuntimeWatcher:
    return _ensure_runtime_watcher("model_adapters", "_adapters_watcher")


def ensure_loop_policy_watcher() -> _RuntimeWatcher:
    return _ensure_runtime_watcher("loop_policies", "_loop_watcher")


def ensure_hook_policy_watcher() -> _RuntimeWatcher:
    return _ensure_runtime_watcher("hook_policies", "_hook_watcher")


def ensure_storage_watcher() -> _RuntimeWatcher:
    return _ensure_runtime_watcher("storages", "_storage_watcher")


def ensure_serializer_watcher() -> _RuntimeWatcher:
    return _ensure_runtime_watcher("serializers", "_serializer_watcher")


def ensure_transport_watcher() -> _RuntimeWatcher:
    return _ensure_runtime_watcher("transports", "_transport_watcher")


def ensure_stream_sink_watcher() -> _RuntimeWatcher:
    return _ensure_runtime_watcher("stream_sinks", "_stream_sink_watcher")


def ensure_gateway_watcher() -> _RuntimeWatcher:
    return _ensure_runtime_watcher("gateways", "_gateway_watcher")


def ensure_engine_watcher() -> _RuntimeWatcher:
    return _ensure_runtime_watcher("engines", "_engine_watcher")


def ensure_context_watcher() -> _RuntimeWatcher:
    return _ensure_runtime_watcher("context_tiers", "_context_watcher")


def warmup_component(
    comp: str, wait_done: bool = False, timeout: float = 2.0
) -> Optional[Set[str]]:
    """单个运行时组件的 warmup（组件级幂等）。

    拆到组件粒度是为了让调用方能在后台线程/分片里逐个预热（原先 11 组件
    一次扫完 7.4s，主线程无 yield 直接冻结）。返回本次扫到的插件名集合；
    该组件已用同一 loader 扫过时返回 None（纯重复轮次，跳过）。

    并发语义：判定在 _warmup_once_lock 内，扫描在锁外（scan_roots 自带
    _scan_lock，锁内调用会与 ensure_*_watcher 的 _watchers_lock 嵌套）。

    perf: (#6b) 新增 wait_done/timeout：预热线程提前预热后，装载段调用方传
    wait_done=True 等待扫描真正完成（后台已完成则常态秒回）；stamp 未命中
    （无人扫过）时自己同步扫（兜底自扫，与旧同步语义等价）。默认
    wait_done=False，行为与旧版完全一致（register_async 后台路径不变）。
    """
    if comp not in _LOADER_SPECS:
        raise KeyError(f"未知运行时组件: {comp}")
    loader = _persistent_loader(comp)
    need_scan = False
    with _warmup_once_lock:
        stamp = _warmup_component_stamps.get(comp)
        if stamp is not None and stamp() is loader:
            ev = _warmup_component_done[comp]
        else:
            _warmup_component_stamps[comp] = ref(loader)
            # 每代独立的完成事件，上一代的后台扫描结束时不能唤醒新实例的读者。
            ev = _warmup_component_done[comp] = threading.Event()
            need_scan = True
    if not need_scan:
        if ev.is_set() or (wait_done and ev.wait(timeout)):
            loader.restore_missing_adapters()
        return None
    t0 = time.perf_counter()
    try:
        loaded = loader.scan_roots()
    except BaseException:
        with _warmup_once_lock:
            if _warmup_component_done.get(comp) is ev:
                _warmup_component_stamps.pop(comp, None)
        raise
    finally:
        # perf: (#6b) 异常也 set：等待方不能永久阻塞在 Event 上
        ev.set()
    cost_ms = (time.perf_counter() - t0) * 1000
    if cost_ms >= 100:
        logger.debug(f"[RuntimeLoader] warmup {comp} = {cost_ms:.0f}ms (plugins={len(loaded)})")
    return loaded


def warmup_host_components() -> Dict[str, Set[str]]:
    """宿主收编本轮和先前预热的实际注册。重复预热仍不扫描、不重新执行插件入口。"""
    loaded = warmup_runtime_components() or {}
    with _warmup_once_lock:
        earlier = [
            (key, stamp(), _warmup_component_done[key])
            for key, stamp in _warmup_component_stamps.items()
            if key not in loaded
        ]
    for key, loader, done in earlier:
        if loader is None or not done.wait(timeout=2.0):
            continue
        with _warmup_once_lock:
            if _warmup_component_done.get(key) is not done or key not in _warmup_component_stamps:
                continue
        with loader._scan_lock:
            loaded[key] = {
                source.removeprefix("plugin:") for source, items in loader._occupied_by_source.items() if items
            }
    return loaded


def warmup_runtime_components() -> Dict[str, Set[str]]:
    """启动期一次性加载五类运行时组件（系统插件 plugins/system 提供默认实现）。

    五类运行时组件（model_adapters / loop_policies / storages / serializers / gateways / engines）
    的默认实现现已迁入系统插件（plugins/system-model-adapters/model_adapters/ 等（拆分前为 plugins/system/），
    serializers,gateways}/），不再需要 builtin 层兜底。registry 完全由插件目录扫描结果填充。

    [PERF 2026-10-24] loader 复用模块级持久实例（原实现每次 ``_make_X_loader()``
    造临时实例）：临时实例与 ``ensure_*_watcher`` 的持久实例各持一份 _occupied /
    _sources / _source_kind 状态，同一 registry 被两套 loader 交替 scan，热重载时
    互相看不见对方占用的 item id（跨根覆盖判定失真），且多造 11 个 loader 对象。

    ⚠️ 并发语义：多线程同时进入时由 _persistent_loader_lock 串行化构造，但
    返回空 dict 不代表未加载——可能是其他线程已完成本轮扫描（调用方不应以
    返回值判定组件是否就绪，需查询对应 registry）。
    """
    result: Dict[str, Set[str]] = {}
    for comp in _LOADER_SPECS:
        loaded = warmup_component(comp)
        if loaded is not None:
            result[comp] = loaded
        # 组件之间让出 GIL：即使被同步调用（测试/冷启动防御路径），主线程也能在
        # 相邻组件的 import 之间推进事件循环，而不是被整段 import 连续占满。
        time.sleep(0)
    return result
