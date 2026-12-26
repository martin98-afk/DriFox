"""单次插件加载拥有的清理动作。断开登记与执行用户代码分离，允许重入。"""

from __future__ import annotations

import threading
from collections.abc import Callable

from loguru import logger


class PluginScope:
    def __init__(self, plugin: str) -> None:
        self.plugin = plugin
        self._lock = threading.Lock()
        self._callbacks: dict[object, Callable[[], object]] = {}
        self.closed = False
        self.policy_version = 0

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
