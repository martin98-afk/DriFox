"""作用域中的启动、清理与 Qt 事件。只在实际使用 UI 资源时导入 Qt。"""

from __future__ import annotations

import inspect
import threading
from time import perf_counter_ns

from loguru import logger

from app.plugins.capabilities import metrics
from app.plugins.capabilities.injection import defer_activation
from app.plugins.capabilities.scope import _run_cleanup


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
        if cleanup:
            _run_cleanup(cleanup)

    def _close(self):
        with self.registry._lock:
            self.closed = True
            self.setup = None
            if (pending := self.scope.pending_setups) is not None:
                pending.pop(self._activate, None)
            cleanup, self.cleanup = self.cleanup, None
        if cleanup:
            _run_cleanup(cleanup)


def _main(fn):
    if threading.current_thread() is threading.main_thread():
        fn()
    else:
        from app.utils.info_bar_guard import post_to_main

        if not post_to_main(fn):
            logger.warning("[Capability] 主线程不可用，跳过 Qt 资源回收")


def _ui_thread():
    from PyQt5.QtCore import QCoreApplication
    from app.utils.info_bar_guard import install_guard

    if threading.current_thread() is not threading.main_thread() or QCoreApplication.instance() is None:
        raise RuntimeError("请在 Qt 主线程登记信号与定时器")
    install_guard()


def bind_owner(scope, owner):
    from PyQt5.QtCore import QObject

    _ui_thread()
    if not isinstance(owner, QObject):
        raise TypeError("owner 必须是 QObject")
    connection = owner.destroyed.connect(scope.dispose)
    try:
        scope.on_dispose(lambda: _main(lambda: QObject.disconnect(connection)))
    except BaseException:
        QObject.disconnect(connection)
        raise


def _listen(pool, callback, *, signal=None, interval=None, latest=False):
    from PyQt5.QtCore import QObject, QTimer

    _ui_thread()
    if not callable(callback) or inspect.iscoroutinefunction(callback):
        raise TypeError("需要同步回调")
    scope = pool._scope
    kind = "timer" if interval is not None else "signal"

    def start():
        source = None
        if interval is not None:
            source = QTimer()
            source.setInterval(interval)
        pending = None
        recipient = callback
        failures = 0

        def invoke(*args):
            nonlocal failures
            fn = recipient
            if fn is None or scope.closed:
                return
            start_ns = perf_counter_ns()
            try:
                fn(*args)
            except Exception, SystemExit:
                failures += 1
                logger.exception("[Capability] {} 的 {} 回调失败", scope.plugin, kind)
                state = "tripped" if failures == 3 else "error"
                if failures == 3:
                    stop()
            else:
                failures = 0
                state = "ok"
            metrics.record(scope.plugin, kind, perf_counter_ns() - start_ns, state)

        def flush():
            nonlocal pending
            args, pending = pending, None
            if args is not None:
                invoke(*args)

        def collect(*args):
            nonlocal pending
            if recipient is None or scope.closed:
                return
            if pending is None:
                QTimer.singleShot(0, flush)
            pending = args

        def detach():
            QObject.disconnect(connection)
            if source is not None:
                source.stop()
                source.deleteLater()

        def close():
            nonlocal recipient, pending
            recipient = pending = None
            _main(detach)

        event = source.timeout if source is not None else signal
        if event is None:
            raise TypeError("需要有效的 Qt 信号")
        connection = event.connect(collect if latest else invoke)
        if source is not None:
            source.start()
        return close

    stop = pool.activate(start)
    return stop


def connect(pool, signal, callback, latest):
    return _listen(pool, callback, signal=signal, latest=latest)


def timer(pool, interval_ms, callback):
    if type(interval_ms) is not int or not 1 <= interval_ms <= 2_147_483_647:
        raise ValueError("定时器间隔须为正整数毫秒")
    return _listen(pool, callback, interval=interval_ms)
