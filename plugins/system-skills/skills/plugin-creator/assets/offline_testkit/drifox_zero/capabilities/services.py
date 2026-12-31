"""插件服务作为普通能力参与依赖注入。宿主只向发布者转发显式调用参数。"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping
from types import FunctionType
from typing import Any
from weakref import ref

from drifox_zero import turns
from drifox_zero.capabilities import catalog
from drifox_zero.capabilities.direct import eligible
from drifox_zero.capabilities.injection import defer_activation, refresh_services
from drifox_zero.capabilities.pool import CapabilityDenied, CapabilityPool
from drifox_zero.capabilities.registry import _Entry, _ProviderBatch


def _validated(pool: CapabilityPool, actions: dict[str, Callable[..., Any]]) -> _Publication:
    if pool._scope is None or not pool._plugin or pool._registry is None:
        raise RuntimeError("只有绑定插件的能力池能发布服务")
    for cid, action in actions.items():
        if catalog.service_owner(cid) != pool._plugin:
            raise PermissionError(f"只能发布 service.{pool._plugin}: 下的服务")
        if pool.status(cid) not in ("available", "unavailable"):
            raise pool._denied(cid)
        if not callable(action):
            raise TypeError("服务操作必须可调用")
    return _Publication(pool, actions)


def publish(pool: CapabilityPool, actions: dict[str, Callable[..., Any]]) -> Callable[[], None]:
    return _validated(pool, actions).start()


def publish_derived(pool: CapabilityPool, actions: dict, dependencies: tuple) -> Callable[[], None] | None:
    """依赖已过期时不交付空的撤销句柄，调用方需撤销本次 setup 并等待下一次通知。"""
    publication = _validated(pool, dict(actions))
    publication.dependencies += dependencies
    withdraw = publication.start()
    return withdraw if publication.actions else None


def publish_group(pool: CapabilityPool, actions: dict[str, Callable[..., Any]]) -> _GroupHandle:
    publication = _validated(pool, actions)
    publication.start()
    return _GroupHandle(publication)


class _GroupHandle:
    """句柄只持有弱引用，不能延长插件寿命，也不能按名称找回新一代发布者。"""

    def __init__(self, publication: _Publication):
        self._owner = ref(publication)

    def __call__(self) -> None:
        if publication := self._owner():
            publication.dispose()

    def replace(self, actions: Mapping[str, Callable[..., Any]]) -> None:
        publication = self._owner()
        if publication is None:
            raise PermissionError("服务组已失效")
        reg = publication.registry
        with reg._lock:
            if not publication._live() or not publication._dependencies_live():
                raise PermissionError("服务组已失效")
            before, original = publication.batch, publication.actions
        if not isinstance(actions, Mapping):
            raise TypeError("需要服务 ID 到操作的映射")
        snapshot = dict(actions)
        if snapshot.keys() != original.keys():
            raise ValueError("替换时必须保留原服务组的全部 ID")
        if not all(map(callable, snapshot.values())):
            raise TypeError("服务操作必须可调用")
        # 构造和检查插件传入的可调用对象可能重入宿主，提交时再次核对原发布记录。
        changes = {cid: action for cid, action in snapshot.items() if action is not original[cid]}
        batch = publication._build_batch(changes)
        with reg._lock:
            if publication.batch is not before or not publication._live() or not publication._dependencies_live():
                raise PermissionError("服务组已失效或被替换")
            if any(reg._entries.get(key) is not entry for key, entry in before.entries.items()):
                raise PermissionError("服务组尚未提交或已被替换")
            if not changes:
                return
            # 只发布变动的操作，保留其余绑定身份。整组授权、冲突检查和撤销仍共用一份记录。
            current = _ProviderBatch()
            current.entries = before.entries | batch.entries
            for key, entry in batch.entries.items():
                turns.advance(before.entries[key], entry, original[key[0]])
            publication.batch = current
            publication.actions = snapshot
            effects = reg._publish_providers(batch, replace=True)
        refresh_services(reg, effects, withdrawing=True)


class _Publication:
    """一次提交中的服务共用生命周期。旧池中的代理仅弱引用发布者。"""

    trial_entries = None
    _checked_ceiling: frozenset[str] | None = None

    def __init__(self, pool: CapabilityPool, actions: dict[str, Callable[..., Any]]) -> None:
        self.registry = pool._registry
        self.plugin = pool._plugin
        self.surface = pool._surface
        self.scope = pool._scope
        # 子作用域可单独撤销，但同一次试载的所有分支必须在同一张表上预留名字。
        self.root = self.scope
        while (parent := getattr(self.root, "parent", None)) is not None:
            self.root = parent
        assert pool._grant is not None
        self.grant = pool._grant
        self.actions = actions
        self.dependencies: tuple[tuple[str, _Entry | None], ...] = self.scope.source_bindings
        self.batch = self._build_batch(actions)

    def _build_batch(self, actions):
        batch = _ProviderBatch()
        for cid, action in actions.items():
            asynchronous = inspect.iscoroutinefunction(action) or (
                type(action) is not FunctionType and inspect.iscoroutinefunction(type(action).__call__)
            )
            provider, resolve = self._provider(cid, asynchronous)
            batch.register(cid, provider, owner=self.plugin, surface=self.surface)
            entry = batch.entries[cid, self.surface]
            entry.publication = ref(self)
            entry.direct = eligible(action)
            if not asynchronous:
                entry.resolve_service = resolve
        return batch

    def _provider(self, cid, asynchronous):
        owner = ref(self)
        plugin = self.plugin
        key = cid, self.surface

        def resolve():
            publication = owner()
            if publication is not None:
                # 查找、代际和依赖检查共用同一快照，实际调用始终在锁外。
                with publication.registry._lock:
                    entry = publication.batch.entries[key]
                    entries = publication.trial_entries
                    if entries is None:
                        entries = publication.registry._entries
                    if (
                        entry.provider is generation()
                        and entries.get(key) is entry
                        and publication._live()
                        and (not publication.dependencies or publication._dependencies_live(entries))
                    ):
                        return turns.resolve(entry, publication.actions[cid])
            raise CapabilityDenied(plugin, cid, set(), reason="disposed")

        def invoke(*args, **kwargs):
            return resolve()(*args, **kwargs)

        async def invoke_async(*args, **kwargs):
            return await resolve()(*args, **kwargs)

        def provider(_):
            return invoke_async if asynchronous else invoke

        generation = ref(provider)
        return provider, resolve

    def _dependencies_live(self, entries=None) -> bool:
        """在注册表锁内核对依赖链。只看绑定身份和授权，不构造实现，不执行插件代码。"""
        # 最常见的是直接依赖宿主或叶子服务。仅在遇到间接依赖时分配遍历栈和去重集合。
        registry = self.registry
        if entries is None:
            entries = registry._entries
        current = self
        pending = checked = None
        while True:
            ceiling = current.grant.ceiling
            for cid, binding in current.dependencies:
                if ceiling is not None and cid not in ceiling and cid not in registry.UNGATED:
                    if binding is None:
                        continue  # 已撤权的可选项仍不可见，不受后续发布影响。
                    return False
                if entries.get((cid, current.surface)) is not binding:
                    return False
                if binding is None or binding.publication is None:
                    continue
                source = binding.publication()
                if source is None or not source._live():
                    return False
                if source.dependencies:
                    if pending is None:
                        pending, checked = [], {self}
                    assert checked is not None
                    if source not in checked:
                        checked.add(source)
                        pending.append(source)
            if not pending:
                return True
            current = pending.pop()

    def _live(self):
        if self.scope.closed or not self.actions:
            return False
        # 服务组只能等键替换。授权上限是不可变集合，收窄后首个访问者重新核对整组。
        ceiling = self.grant.ceiling
        if ceiling is not None and ceiling is not self._checked_ceiling:
            if not self.actions.keys() <= ceiling:
                return False
            self._checked_ceiling = ceiling
        return True

    def start(self):
        with self.registry._lock:
            # 构造转发函数可能触发插件属性访问器。仅在原授权仍有效时预留名字。
            if not self._live():
                raise CapabilityDenied(self.plugin, next(iter(self.actions)), set())
            if self.root.publications is None:
                self.root.publications = {}
            for key in self.batch.entries:
                if key in self.root.publications:
                    raise RuntimeError(f"服务 {key[0]} 已注册，须先撤销旧实现")
            self.dispose = self.scope.on_dispose(self._close)
            self.root.publications.update(dict.fromkeys(self.batch.entries, self))
            self.scope.effects[self] = None
            if defer_activation(self):
                return self.dispose
        self._activate()
        return self.dispose

    def _activate(self):
        reg = self.registry
        try:
            with reg._lock:
                if not self._live() or not self._dependencies_live():
                    self.dispose()
                    return
                for key in self.batch.entries:
                    if key in reg._entries:
                        raise RuntimeError(f"服务 {key[0]} 已注册，须先撤销旧实现")
                effects = reg._publish_providers(self.batch)
        except Exception:
            self.dispose()
            raise
        refresh_services(reg, effects)

    def refresh(self):
        if not self._live():
            self.dispose()

    def _close(self):
        reg = self.registry
        with reg._lock:
            self.scope.effects.pop(self, None)
            for key in self.batch.entries:
                if self.root.publications.get(key) is self:
                    del self.root.publications[key]
            if self.scope.pending_setups is not None:
                self.scope.pending_setups.pop(self._activate, None)
            self.trial_entries = None
            self.actions = {}
            self.dependencies = ()
            # 分支关闭时只在首个仍占有登记的清理动作上扫描同根发布项。
            # 已被整批摘除的旧回调不应重复扫描，也不能摘除后来重新占用该 ID 的实现。
            if not any(reg._entries.get(key) is entry for key, entry in self.batch.entries.items()):
                return
            scopes = (self.root,) if self.scope.closed else ()
            effects = detach_inactive(reg, scopes, self.batch.entries)
        refresh_services(reg, effects, withdrawing=True)


def detach_inactive(registry, scopes, entries=None):
    """注册表锁内摘除已关闭或失去授权的服务。先撤完所有绑定，解锁后再统一通知。"""
    retiring = dict(entries or {})
    for scope in scopes:
        if not scope.publications:
            continue
        # 服务组共用一个授权检查。逐 ID 检查整组会让一次撤权的开销随组大小平方增长。
        for publication in dict.fromkeys(scope.publications.values()):
            if publication._live():
                continue
            for key, entry in publication.batch.entries.items():
                if scope.publications.get(key) is publication:
                    del scope.publications[key]
                    retiring[key] = entry
    effects = {}
    changed = {}
    for key, entry in retiring.items():
        if registry._entries.get(key) is entry:
            del registry._entries[key]
            changed.setdefault(key[1], set()).add(key[0])
            effects.update(registry._effects.get(key, {}))
    if changed:
        registry._providers_changed(changed, set())
    return effects


def prepare_swap(registry, retired, candidates):
    """锁内预检服务归属，交由加载器在组件表提交成功后一次切换。此处不执行插件回调。"""
    before = {
        key: publication.batch.entries[key]
        for scope in retired
        for key, publication in (scope.publications or {}).items()
        if registry._entries.get(key) is publication.batch.entries[key]
    }
    incoming = {}
    publications = {}

    def validate(publication, cid):
        if not publication._live() or not publication._dependencies_live(publication.trial_entries):
            raise RuntimeError(f"试载服务 {cid} 已失效")

    for scope in candidates:
        for key, publication in (scope.publications or {}).items():
            # 整组共享授权上限和依赖链。每阶段各查一次，归属冲突仍逐个 ID 核对。
            if publication not in publications:
                validate(publication, key[0])
                publications[publication] = key[0]
            current = registry._entries.get(key)
            if key in incoming or (current is not None and current is not before.get(key)):
                raise RuntimeError(f"服务 {key[0]} 已被占用")
            incoming[key] = publication

    def commit():
        # 组件注册表替换允许重入。若分支已被关闭或服务被第三方取代，不能复活已撤销的绑定。
        for publication, cid in publications.items():
            validate(publication, cid)
        for key in incoming:
            if registry._entries.get(key) is not before.get(key):
                raise RuntimeError(f"试载服务 {key[0]} 已失效")
        changed = {}
        effects = {}
        for key, entry in before.items():
            if key not in incoming and registry._entries.get(key) is entry:
                del registry._entries[key]
                changed.setdefault(key[1], set()).add(key[0])
                effects.update(registry._effects.get(key, {}))
        for publication in publications:
            publication.trial_entries = None
            publication.scope.pending_setups.pop(publication._activate, None)
        for key, publication in incoming.items():
            entry = publication.batch.entries[key]
            if key in before and turns.has_sessions():
                old = before[key].publication()
                if old is not None and not old.dependencies and not publication.dependencies:
                    # 只迁移独立函数。绑定管理器、进程代理和注入的动作由各自生命周期管理。
                    action = old.actions[key[0]]
                    new_action = publication.actions[key[0]]
                    if (
                        inspect.isfunction(action)
                        and not action.__closure__
                        and inspect.isfunction(new_action)
                        and not new_action.__closure__
                        and inspect.iscoroutinefunction(action) == inspect.iscoroutinefunction(new_action)
                    ):
                        turns.advance(before[key], entry, action)
            registry._entries[key] = entry
            changed.setdefault(key[1], set()).add(key[0])
            effects.update(registry._effects.get(key, {}))
        if changed:
            registry._providers_changed(changed, set())
        # 依赖清理和重新绑定必须等组件锁释放后执行。
        return lambda: refresh_services(registry, effects, withdrawing=True)

    return commit
