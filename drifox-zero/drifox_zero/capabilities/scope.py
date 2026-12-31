"""单次插件加载拥有的清理动作。断开登记与执行用户代码分离，允许重入。"""

from __future__ import annotations

import inspect
import logging
import threading
from collections.abc import Callable
from itertools import count
from pathlib import Path
from typing import Any
from weakref import WeakSet

logger = logging.getLogger(__name__)


def _run_cleanup(callback: Callable[[], object]) -> None:
    try:
        result = callback()
    except SystemExit as exc:
        raise RuntimeError("插件清理时请求退出") from exc
    # 同步包装器也可能误返回协程。关闭尚未启动的协程，避免悬挂或在卸载后才运行。
    if inspect.iscoroutine(result):
        result.close()
        raise TypeError("on_dispose 清理函数必须同步完成")


class Grant:
    """同一批池和已取出的函数共享上限。旧许可只收窄，闲置期间也不能漏掉一次撤权。"""

    ceiling: frozenset[str] | None = None
    _direct_calls = None


_generations = count(1)


class CleanupStack:
    """一次绑定只需清理动作，不分配整套插件授权、发布表和代号。"""

    __slots__ = ("_callbacks", "_lock", "_closed", "plugin", "_direct_calls")

    def __init__(self, plugin: str) -> None:
        self.plugin = plugin
        self._closed = False
        self._direct_calls = None
        self._lock = threading.Lock()
        self._callbacks: dict[object, Callable[[], object]] = {}

    @property
    def closed(self):
        return self._closed

    @closed.setter
    def closed(self, value):
        self._closed = value
        if value and self._direct_calls:
            from .direct import revoke

            revoke(self._direct_calls)

    def on_dispose(self, callback: Callable[[], object]) -> Callable[[], None]:
        """返回可提前执行的清理函数。手动释放与卸载并发时，只有一个调用方能取到动作。"""
        if not callable(callback) or inspect.iscoroutinefunction(callback):
            raise TypeError("on_dispose 需要同步无参可调用对象")
        token = object()
        with self._lock:
            if self.closed:
                raise RuntimeError(f"插件 {self.plugin} 已卸载，不能继续登记清理动作")
            self._callbacks[token] = callback

        return _DisposeHandle(self, token)

    def close(self) -> None:
        with self._lock:
            self.closed = True
            callbacks, self._callbacks = self._callbacks, {}
        for action in reversed(callbacks.values()):
            try:
                _run_cleanup(action)
            except Exception:
                logger.exception(f"[Capability] 插件 {self.plugin} 释放资源失败，继续清理")


class _DisposeHandle:
    """句柄只保存栈和令牌，避免每个常驻订阅都持有函数和闭包单元。"""

    __slots__ = ("_stack", "_token", "__weakref__")

    def __init__(self, stack: CleanupStack, token: object) -> None:
        self._stack: CleanupStack | None = stack
        self._token = token

    def __call__(self) -> None:
        stack = self._stack
        if stack is None:
            return
        with stack._lock:
            action = stack._callbacks.pop(self._token, None)
            # 调用方可能长期保存退订句柄，不再通过它持有插件作用域。
            self._stack = None
        if action is not None:
            _run_cleanup(action)


class TrialSetups(dict):
    """补偿动作挂在原有清理栈上，只有试载失败才会取到回调。"""

    published = False
    _undo: dict[object, Callable] | None = None

    def compensation(self, action):
        if self.published:
            raise RuntimeError("试载已经提交")
        if self._undo is None:
            self._undo = {}
        actions = self._undo
        key = object()
        actions[key] = action

        def undo():
            if (callback := actions.pop(key, None)) is not None:
                return callback()

        return undo

    def seal(self):
        # 提交的临界区只解除回调，保留强引用至锁外，避免在注册表锁内运行析构器。
        self.published = True
        if self._undo:
            keep = tuple(self._undo.values())
            self._undo.clear()
            return keep


class PluginScope(CleanupStack):
    # 直接挂载的 Context 可在依赖就绪后发布自己的服务，嵌套挂载继承相同的依赖前提。
    source_bindings: tuple = ()
    # 服务试载独占的源码快照。非服务组件不需要为此分配字典。
    _service_inputs: dict[Path, tuple[Path, bytes]] | None = None
    _service_revision: tuple[Path, bytes] | None = None
    _service_sources: dict[Path, bytes] | None = None
    _reload_holds: int = 0
    _resume_reload: Callable[[], None] | None = None

    def __init__(self, plugin: str, surface: str = "") -> None:
        super().__init__(plugin)
        self.generation = next(_generations)
        self.resource_identity: tuple | None = None
        self.surface = surface
        # 对应注册表的能力索引，按作用域保留一次登记顺序。只在注册表锁内修改。
        self.effects: dict[Any, None] = {}
        self.has_service_grants = False
        # 按加载实例预留服务名，试载中即可拒绝重复发布，不与常驻版本争用。
        self.publications: dict[tuple[str, str], Any] | None = None
        # 试载组件时先登记启动动作，待注册表提交并释放扫描锁后统一激活。
        self._pending_setups: dict[Callable[[], None], None] | None = None
        self.grant = Grant()
        self._previous: WeakSet[Grant] | None = None

    @property
    def pending_setups(self) -> dict[Callable[[], None], None] | None:
        return self._pending_setups

    @pending_setups.setter
    def pending_setups(self, value: dict[Callable[[], None], None] | None) -> None:
        self._pending_setups = value

    def hold_reload(self) -> Callable[[], None]:
        """子作用域只可延后自身服务的源码更新。卸载、替换和撤权始终优先。"""
        root = self
        while isinstance(root, BranchScope):
            root = root.parent
        if root.surface != "services":
            raise RuntimeError("只有服务入口能延后源码更新")
        with root._lock:
            if self.closed:
                raise RuntimeError("插件已卸载")
            root._reload_holds += 1

        def release():
            with root._lock:
                root._reload_holds -= 1
                if root._reload_holds:
                    return
                resume, root._resume_reload = root._resume_reload, None
            if resume is not None and not root.closed:
                resume()

        try:
            return self.on_dispose(release)
        except RuntimeError:
            release()
            raise

    def defer_reload(self, resume: Callable[[], None]) -> bool:
        with self._lock:
            if self.closed or not self._reload_holds:
                return False
            self._resume_reload = resume
            return True

    def restrict(self, declared: frozenset[str] | None) -> None:
        """注册表锁内调用。仅持有旧许可的弱引用，不保留池、宿主或历史清单链。"""
        if declared is None:
            return
        if self._previous is None:
            self._previous = WeakSet()
        self._previous.add(self.grant)
        for grant in self._previous:
            grant.ceiling = declared if grant.ceiling is None else grant.ceiling & declared
            if grant._direct_calls:
                from .direct import revoke

                revoke(grant._direct_calls)
        self.grant = Grant()

    def close(self) -> None:
        super().close()
        self.source_bindings = ()

    def snapshot(self) -> dict:
        with self._lock:
            worker = getattr(self, "worker", None)
            return {
                "plugin": self.plugin,
                "surface": self.surface,
                "generation": self.generation,
                "parent": getattr(getattr(self, "parent", None), "generation", None),
                "resources": len(self._callbacks),
                "trial": self.pending_setups is not None,
                **({"process": worker.snapshot()} if worker is not None else {}),
                "closed": self.closed,
            }


class BranchScope(PluginScope):
    """子作用域可提前关闭，父作用域退役即失效，试载时共用根的待发布队列。"""

    def __init__(self, parent: PluginScope):
        self.parent = parent
        super().__init__(parent.plugin, parent.surface)
        self.source_bindings = parent.source_bindings
        self.dispose = parent.on_dispose(self.close)

    @CleanupStack.closed.getter
    def closed(self):
        return self._closed or self.parent.closed

    @property
    def pending_setups(self):
        return self.parent.pending_setups

    @pending_setups.setter
    def pending_setups(self, value):
        if value is not None:
            raise RuntimeError("子作用域只能随父级一起提交")
