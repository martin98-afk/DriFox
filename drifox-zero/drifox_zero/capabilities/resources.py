"""跟随插件作用域启动和清理的资源。"""

from __future__ import annotations

import inspect
import logging
from contextlib import AbstractContextManager, ExitStack
from time import perf_counter_ns

from drifox_zero.capabilities import metrics
from drifox_zero.capabilities.injection import defer_activation
from drifox_zero.capabilities.scope import _run_cleanup

logger = logging.getLogger(__name__)


def enter_context[T](register, manager: AbstractContextManager[T]) -> T:
    """立即进入资源，登记与卸载并发时也不能漏掉刚获得的资源。"""
    stack = ExitStack()
    value = stack.enter_context(manager)
    try:
        register(stack.close)
    except BaseException:
        stack.close()
        raise
    return value


class Activation:
    """候选注册成功后才启动。初始化期间发生卸载也只清理一次。"""

    def __init__(self, pool, setup):
        if not callable(setup) or inspect.iscoroutinefunction(setup):
            raise TypeError("activate 需要同步初始化函数")
        self.registry = pool._registry
        self.scope = pool._scope
        if self.registry is None or self.scope is None:
            raise RuntimeError("只有绑定插件的能力池能登记资源")
        self.plugin = self.scope.plugin
        self.setup = setup
        self.cleanup = None
        self.closed = False
        with self.registry._lock:
            self.stop = self.scope.on_dispose(self._close)
            if defer_activation(self):
                return
        self._activate()

    def _activate(self):
        with self.registry._lock:
            if self.closed or self.scope.closed or self.setup is None:
                return
            setup, self.setup = self.setup, None
        start = perf_counter_ns()
        try:
            cleanup = setup()
            if inspect.iscoroutine(cleanup):
                cleanup.close()
                raise TypeError("activate 不接受协程")
            if cleanup is not None and (not callable(cleanup) or inspect.iscoroutinefunction(cleanup)):
                raise TypeError("初始化应返回同步清理函数或 None")
        except BaseException as exc:
            self.stop()
            metrics.record(self.plugin, "activate", perf_counter_ns() - start, "error")
            if isinstance(exc, SystemExit):
                raise RuntimeError("初始化请求退出") from exc
            raise
        metrics.record(self.plugin, "activate", perf_counter_ns() - start)
        with self.registry._lock:
            if not self.closed and not self.scope.closed:
                self.cleanup = cleanup
                return
        if cleanup is not None:
            _run_cleanup(cleanup)

    def _close(self):
        with self.registry._lock:
            self.closed = True
            self.setup = None
            if (pending := self.scope.pending_setups) is not None:
                pending.pop(self._activate, None)
            cleanup, self.cleanup = self.cleanup, None
        if cleanup is not None:
            _run_cleanup(cleanup)
