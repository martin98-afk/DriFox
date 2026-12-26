"""插件服务作为普通能力参与依赖注入。宿主只向发布者转发显式调用参数。"""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any
from weakref import ref

from app.plugins.capabilities import catalog
from app.plugins.capabilities.injection import defer_activation, refresh_services
from app.plugins.capabilities.pool import CapabilityDenied, CapabilityPool
from app.plugins.capabilities.registry import _ProviderBatch


def publish(pool: CapabilityPool, actions: dict[str, Callable[..., Any]]) -> Callable[[], None]:
    if pool._scope is None or not pool._plugin or pool._registry is None:
        raise RuntimeError("只有绑定插件的能力池能发布服务")
    for cid, action in actions.items():
        if catalog.service_owner(cid) != pool._plugin:
            raise PermissionError(f"只能发布 service.{pool._plugin}: 下的服务")
        if pool.status(cid) not in ("available", "unavailable"):
            raise pool._denied(cid)
        if not callable(action):
            raise TypeError("服务操作必须可调用")
    return _Publication(pool, actions).start()


class _Publication:
    """一次提交中的服务共用生命周期。旧池中的代理仅弱引用发布者。"""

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
        self.batch = _ProviderBatch()
        for cid, action in actions.items():
            asynchronous = inspect.iscoroutinefunction(action) or inspect.iscoroutinefunction(type(action).__call__)
            provider = self._provider(cid, asynchronous)
            self.batch.register(cid, provider, owner=self.plugin, surface=self.surface)

    def _provider(self, cid, asynchronous):
        owner = ref(self)
        plugin = self.plugin

        def resolve():
            publication = owner()
            if publication is not None:
                action = publication.actions.get(cid)
                if action is not None and publication._live():
                    return action
            raise CapabilityDenied(plugin, cid, set(), reason="disposed")

        def invoke(*args, **kwargs):
            return resolve()(*args, **kwargs)

        async def invoke_async(*args, **kwargs):
            return await resolve()(*args, **kwargs)

        return lambda _: invoke_async if asynchronous else invoke

    def _live(self):
        ceiling = self.grant.ceiling
        return not self.scope.closed and bool(self.actions) and (ceiling is None or self.actions.keys() <= ceiling)

    def start(self):
        with self.registry._lock:
            if self.root.service_keys is None:
                self.root.service_keys = set()
            for key in self.batch.entries:
                if key in self.root.service_keys:
                    raise RuntimeError(f"服务 {key[0]} 已注册，须先撤销旧实现")
            self.dispose = self.scope.on_dispose(self._close)
            self.root.service_keys.update(self.batch.entries)
            self.scope.effects[self] = None
            if defer_activation(self):
                return self.dispose
        self._activate()
        return self.dispose

    def _activate(self):
        reg = self.registry
        try:
            with reg._lock:
                if not self._live():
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
            self.root.service_keys.difference_update(self.batch.entries)
            if self.scope.pending_setups is not None:
                self.scope.pending_setups.pop(self._activate, None)
            self.actions = {}
            changed = set()
            effects = {}
            for key, entry in self.batch.entries.items():
                if reg._entries.get(key) is entry:
                    del reg._entries[key]
                    changed.add(key[0])
                    effects.update(reg._effects.get(key, {}))
            if changed:
                reg._providers_changed({self.surface: changed}, set())
        refresh_services(reg, effects, withdrawing=True)
