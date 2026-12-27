"""绑定调用方权限的只读接口。"""

from __future__ import annotations

from typing import Any, Callable, Tuple


class ReadOnlyFacade:
    """白名单只读代理：名单外的属性访问一律 ``AttributeError``。

    不做属性缓存（目标对象的绑定方法随实例状态变化，缓存会拿到过期引用）。
    """

    __slots__ = ("_obj", "_methods", "_facet", "_wrap")

    def __init__(self, obj: Any, methods: Tuple[str, ...], facet: str) -> None:
        object.__setattr__(self, "_obj", obj)
        object.__setattr__(self, "_methods", frozenset(methods))
        object.__setattr__(self, "_facet", facet)
        self._wrap = None

    def _guarded(self, wrap: Callable) -> ReadOnlyFacade:
        """为使用方创建独立的可撤销视图，保留白名单和方法延迟查找。"""
        view = ReadOnlyFacade(self._obj, tuple(self._methods), self._facet)
        view._wrap = wrap
        return view

    def __getattr__(self, name: str) -> Any:
        methods = object.__getattribute__(self, "_methods")
        if name not in methods:
            facet = object.__getattribute__(self, "_facet")
            raise AttributeError(f"能力面 {facet} 不暴露 {name}（白名单: {sorted(methods)}）")
        # 目标缺该方法时同样抛 AttributeError —— 调用方的 getattr 回退照常生效
        method = getattr(object.__getattribute__(self, "_obj"), name)
        return self._wrap(method) if self._wrap is not None and callable(method) else method

    def __dir__(self) -> list:
        return sorted(object.__getattribute__(self, "_methods"))
