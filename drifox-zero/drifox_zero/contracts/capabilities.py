# -*- coding: utf-8 -*-
"""能力池契约：等级 / 能力定义 / 池上下文 / 池视图 Protocol。

运行时实现见 drifox_zero/capabilities/。本文件只放类型，不 import 任何
运行时对象（避免 contracts ↔ capabilities 循环依赖）。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, FrozenSet, List, Protocol, Tuple, runtime_checkable

from drifox_zero.distribution import primary_surface

# provider 签名：单参 (host) 或双参 (host, PoolContext)
CapabilityProvider = Callable[..., Any]


class CapabilityLevel(str, Enum):
    """审核用语义分级。运行时按插件声明裁剪，不按 level 裁剪。"""

    NONE = "none"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


@dataclass(frozen=True)
class CapabilitySpec:
    """一条能力定义（catalog 的唯一数据单元）。"""

    id: str
    group: str
    level: CapabilityLevel
    summary: str
    surfaces: FrozenSet[str] = field(default_factory=lambda: frozenset({primary_surface()}))
    legacy_keys: Tuple[str, ...] = ()
    # pool 取值形态（单一真相源，供 AST 静态检查与调用方自查）：
    #   "factory" — pool 值是闭包/工厂，需再调用一次拿到对象再用（facade 模式，默认）
    #   "value"   — pool 值即终值（dict/宿主实例等），直接用；再调用 = 形态 bug
    # （#23：本次 'dict' object is not callable 的根因即调用方多调了一层）
    value_style: str = "factory"


@dataclass(frozen=True)
class PoolContext:
    """构建池时传给双参 provider 的上下文（插件身份 + 所在 surface）。"""

    plugin: str
    surface: str
    registry: Any
    # 与本次建池绑定的作用域和授权，供延迟执行的宿主代理使用。禁止按插件名重新取当前代。
    scope: Any = field(default=None, repr=False, compare=False)
    check_access: Callable[[], None] | None = field(default=None, repr=False, compare=False)


@runtime_checkable
class CapabilityPoolView(Protocol):
    """插件侧看到的能力池视图（dict 风格）。"""

    def __contains__(self, cap_id: object) -> bool: ...

    def __getitem__(self, cap_id: str) -> Any: ...

    def names(self) -> List[str]: ...

    def group(self, group: str) -> Dict[str, Any]: ...


@runtime_checkable
class ScopedCapabilityPoolView(CapabilityPoolView, Protocol):
    """支持必需能力批量取用和卸载清理的扩展视图，保留原有最小协议。"""

    def status(self, cap_id: str) -> str: ...

    def require(self, *cap_ids: str) -> Dict[str, Any]: ...

    def on_dispose(self, callback: Callable[[], object]) -> Callable[[], None]: ...


class InjectedCapabilities(dict[str, Any]):
    """一次 setup 的能力快照。清理跟随本轮绑定，初始化中途失败也会执行。"""

    __slots__ = ("_branch", "_exports", "_register", "_withdraw")

    def __init__(self, values: dict[str, Any], register: Callable[[Callable[[], object]], Callable[[], None]]):
        super().__init__(values)
        self._register = register
        self._withdraw: Callable[[], None] | None = None
        self._branch: Callable[..., ManagedCapabilityPoolView] | None = None
        self._exports: dict[str, Callable[..., Any]] | None = None

    def branch(self, *cap_ids: str) -> ManagedCapabilityPoolView:
        """仅在 setup 期间从本轮已注入的能力中选取，随此次绑定自动关闭。"""
        if self._branch is None:
            raise RuntimeError("只能在 setup 期间创建依赖分支")
        return self._branch(*cap_ids)

    def provide(self, cap_id: str, action: Callable[..., Any]) -> None:
        """在 setup 返回后一起发布，跟随本轮绑定释放。"""
        if self._exports is None:
            raise RuntimeError("只能在 setup 期间声明服务")
        if cap_id in self._exports:
            raise RuntimeError(f"服务 {cap_id} 已注册")
        self._exports[cap_id] = action

    def on_dispose(self, callback: Callable[[], object]) -> Callable[[], None]:
        return self._register(callback)

    def enter_context[T](self, manager: AbstractContextManager[T]) -> T:
        """随这次依赖绑定退出，重新注入时使用全新的资源。"""
        from drifox_zero.capabilities.resources import enter_context

        return enter_context(self._register, manager)


class ServiceGroupHandle(Protocol):
    """调用句柄撤回整组，replace 只替换这次发布的相同 ID。"""

    def __call__(self) -> None: ...

    def replace(self, actions: Mapping[str, Callable[..., Any]]) -> None: ...


class InjectionHandle(Protocol):
    """调用句柄停止本功能。可读取脱敏状态，并重试失败的绑定。"""

    def __call__(self) -> None: ...

    def snapshot(self) -> dict[str, Any]: ...

    def retry(self) -> bool: ...


@runtime_checkable
class InjectableCapabilityPoolView(ScopedCapabilityPoolView, Protocol):
    """支持按能力依赖自动初始化、重新绑定和回收的池。"""

    def inject(
        self,
        required: Iterable[str],
        setup: Callable[[InjectedCapabilities], Callable[[], object] | None],
        *,
        optional: Iterable[str] = (),
    ) -> InjectionHandle: ...


@runtime_checkable
class RestrictableCapabilityPoolView(InjectableCapabilityPoolView, Protocol):
    """可将部分能力传给子功能，旧版最小协议仍独立可用。"""

    def restrict(self, *cap_ids: str) -> RestrictableCapabilityPoolView: ...


@runtime_checkable
class ServiceCapabilityPoolView(RestrictableCapabilityPoolView, Protocol):
    """可在当前入口发布本插件的服务操作。"""

    def provide(self, cap_id: str, action: Callable[..., Any]) -> Callable[[], None]: ...


@runtime_checkable
class GroupedServicePoolView(ServiceCapabilityPoolView, Protocol):
    """支持成组发布和原子替换的入口。原有单服务协议仍可独立实现。"""

    def provide_many(self, actions: Mapping[str, Callable[..., Any]]) -> ServiceGroupHandle: ...


@runtime_checkable
class ManagedCapabilityPoolView(ServiceCapabilityPoolView, Protocol):
    """新资源管理协议，保留旧插件的最小接口。"""

    def branch(self, *cap_ids: str, owner: Any = None) -> ManagedCapabilityPoolView: ...
    def close(self) -> None: ...
    def activate(self, setup: Callable) -> Callable[[], None]: ...
