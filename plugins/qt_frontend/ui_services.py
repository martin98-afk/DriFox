"""UI 组件将具名操作发布到自己的能力池。兼容门面只缓存接口，调用仍经过原池的有效性检查。"""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from typing import Callable


@dataclass(frozen=True, slots=True)
class PublishedService:
    cap_id: str
    methods: frozenset[str]
    properties: frozenset[str]
    withdraw: Callable[[], None]

    @classmethod
    def publish(cls, pool, cap_id, instance, methods, properties):
        methods = frozenset(methods)
        properties = frozenset(properties)
        if (
            not methods
            or methods & properties
            or any(not key.isidentifier() or key.startswith("_") for key in methods | properties)
        ):
            raise ValueError(f"{cap_id} 须声明互不重叠的公开操作和属性")
        if any(not callable(getattr(instance, key, None)) for key in methods):
            raise TypeError(f"{cap_id} 缺少已声明的操作")

        def dispatch(operation, /, *args, **kwargs):
            if operation in methods:
                return getattr(instance, operation)(*args, **kwargs)
            if operation in properties and not args and not kwargs:
                return getattr(instance, operation)
            raise AttributeError(f"{cap_id} 未公开操作 {operation}")

        return cls(cap_id, methods, properties, pool.provide(cap_id, dispatch))

    def bind(self, pool):
        if pool is None or self.cap_id not in pool:
            return None
        return _ServiceView(pool[self.cap_id], self.methods, self.properties)


@dataclass(frozen=True, slots=True)
class _ServiceView:
    _call: Callable
    _methods: frozenset[str]
    _properties: frozenset[str]

    def __getattr__(self, key):
        if key in self._methods:
            return partial(self._call, key)
        if key in self._properties:
            return self._call(key)
        raise AttributeError(key)
