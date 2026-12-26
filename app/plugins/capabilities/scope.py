"""单次插件加载拥有的清理动作。断开登记与执行用户代码分离，允许重入。"""

from __future__ import annotations

import threading
from collections.abc import Callable
from weakref import WeakSet

from loguru import logger


class Grant:
    """同一批池和已取出的函数共享上限。旧许可只收窄，闲置期间也不能漏掉一次撤权。"""

    ceiling: frozenset[str] | None = None


class PluginScope:
    def __init__(self, plugin: str) -> None:
        self.plugin = plugin
        self._lock = threading.Lock()
        self._callbacks: dict[object, Callable[[], object]] = {}
        self.closed = False
        # 试载工具时先登记启动动作，待注册表提交并释放扫描锁后统一激活。
        self.pending_setups: dict[Callable[[], None], None] | None = None
        self.grant = Grant()
        self._previous: WeakSet[Grant] | None = None

    def restrict(self, declared: frozenset[str] | None) -> None:
        """注册表锁内调用。仅持有旧许可的弱引用，不保留池、宿主或历史清单链。"""
        if declared is None:
            return
        if self._previous is None:
            self._previous = WeakSet()
        self._previous.add(self.grant)
        for grant in self._previous:
            grant.ceiling = declared if grant.ceiling is None else grant.ceiling & declared
        self.grant = Grant()

    def on_dispose(self, callback: Callable[[], object]) -> Callable[[], None]:
        """返回可提前执行的清理函数。手动释放与卸载并发时，只有一个调用方能取到动作。"""
        if not callable(callback):
            raise TypeError("on_dispose 需要无参可调用对象")
        token = object()
        with self._lock:
            if self.closed:
                raise RuntimeError(f"插件 {self.plugin} 已卸载，不能继续登记清理动作")
            self._callbacks[token] = callback

        def dispose() -> None:
            with self._lock:
                action = self._callbacks.pop(token, None)
            if action is not None:
                action()

        return dispose

    def close(self) -> None:
        with self._lock:
            self.closed = True
            callbacks, self._callbacks = self._callbacks, {}
        for action in reversed(callbacks.values()):
            try:
                action()
            except Exception:
                logger.exception(f"[Capability] 插件 {self.plugin} 释放资源失败，继续清理")
