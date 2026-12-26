"""能力依赖的局部生命周期。只在注册表锁内选取绑定，锁外调用插件。"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from typing import Any

from loguru import logger

from app.plugins.capabilities.pool import CapabilityPool

Cleanup = Callable[[], object]
Setup = Callable[[dict[str, Any]], Cleanup | None]

_ui_loading = threading.local()


@contextmanager
def defer_ui_injections():
    """嵌套加载共用队列。最外层 UI 加载锁释放后，只启动仍有效的依赖。"""
    if getattr(_ui_loading, "pending", None) is not None:
        yield
        return
    pending = _ui_loading.pending = []
    try:
        yield
    finally:
        del _ui_loading.pending
        for effect in pending:
            try:
                effect._activate()
            except Exception:
                logger.exception(f"[Capability] {effect.plugin} 注册后启动 UI 依赖失败")


def inject(pool: CapabilityPool, required: Iterable[str], setup: Setup) -> Callable[[], None]:
    """登记一个依赖项集合。缺少实现时等待，权限或入口有误则立即拒绝。"""
    if pool._scope is None:
        raise RuntimeError("只有绑定插件的能力池能登记依赖")
    if not callable(setup):
        raise TypeError("setup 必须可调用")
    ids = tuple(dict.fromkeys((required,) if isinstance(required, str) else required))
    if not ids or not all(isinstance(cid, str) and cid for cid in ids):
        raise ValueError("至少需要一个有效的能力 ID")
    return _Injection(pool, ids, setup).start()


class _Injection:
    def __init__(self, pool: CapabilityPool, ids: tuple[str, ...], setup: Setup) -> None:
        self.pool = pool
        assert pool._scope is not None
        self.scope = pool._scope
        self.plugin = pool._plugin
        self.registry = pool._registry
        self.ids = ids
        self.setup = setup
        self.bindings: tuple | None = None
        self.cleanup: Cleanup | None = None
        self.running = self.dirty = self.closed = False
        self._post: Callable[[Callable[[], None]], bool] | None = None

    def start(self) -> Callable[[], None]:
        if self.pool._surface == "ui":
            if threading.current_thread() is not threading.main_thread():
                raise RuntimeError("UI 能力依赖须在主线程登记")
            from app.utils.info_bar_guard import install_guard, post_to_main

            install_guard()
            self._post = post_to_main
        with self.registry._lock:
            for cid in self.ids:
                if self.pool.status(cid) not in ("available", "unavailable"):
                    raise self.pool._denied(cid)
            self.dispose = self.pool.on_dispose(self._close)
            pending = self.scope.pending_setups
            if pending is not None:
                pending[self._activate] = None
                return self.dispose
            if self._post and (queue := getattr(_ui_loading, "pending", None)) is not None:
                queue.append(self)
                return self.dispose
        self._activate()
        return self.dispose

    def _activate(self) -> None:
        with self.registry._lock:
            if self.closed or self.scope.closed:
                return
            for cid in self.ids:
                self.registry._effects.setdefault((cid, self.pool._surface), {})[self] = None
            self.running = self.dirty = True
        try:
            self._drain(initial=True)
        except Exception:
            self.dispose()
            raise

    def _close(self) -> None:
        with self.registry._lock:
            self.closed = True
            pending = self.scope.pending_setups
            if pending is not None:
                pending.pop(self._activate, None)
                return
            for cid in self.ids:
                key = (cid, self.pool._surface)
                group = self.registry._effects.get(key)
                if group is None:
                    continue
                group.pop(self, None)
                if not group:
                    del self.registry._effects[key]
        self.refresh()

    def refresh(self) -> None:
        # 多次变更合并为一次核对，setup 或 cleanup 反向更改注册时不递归调用。
        with self.registry._lock:
            self.dirty = True
            if self.running:
                return
            self.running = True
        if self._post and threading.current_thread() is not threading.main_thread():
            if not self._post(self._drain):
                with self.registry._lock:
                    self.running = False
                logger.warning(f"[Capability] {self.plugin} 无可用的主线程，跳过 UI 依赖更新")
            return
        self._drain()

    def _drain(self, *, initial: bool = False) -> None:
        for _ in range(16):
            with self.registry._lock:
                if not self.dirty:
                    self.running = False
                    return
                self.dirty = False
            try:
                self._update()
            except Exception:
                if initial:
                    with self.registry._lock:
                        self.running = False
                    raise
                logger.exception(f"[Capability] {self.plugin} 初始化依赖 {self.ids} 失败")
        # 插件每次启动都替换自己的依赖时，终止反馈循环，避免占满事件线程。
        logger.error(f"[Capability] {self.plugin} 反复更改自身依赖 {self.ids}，停止该功能")
        self.dispose()
        self._stop()
        with self.registry._lock:
            self.running = False

    def _stop(self) -> None:
        previous, self.cleanup = self.cleanup, None
        self.bindings = None
        if previous is not None:
            try:
                previous()
            except Exception:
                logger.exception(f"[Capability] {self.plugin} 清理依赖 {self.ids} 失败")

    def _update(self) -> None:
        with self.registry._lock:
            pool = self.pool
            allowed = pool._allowed()
            missing = [cid for cid in self.ids if cid not in allowed]
            denied = any(pool.status(cid) != "unavailable" for cid in missing)
            desired = None if self.closed or missing else tuple(pool._providers[cid] for cid in self.ids)
        if denied and not self.closed:
            self.dispose()
        if self.bindings == desired:
            return
        self._stop()
        if desired is None or self.dirty or self.closed:
            return
        values = pool.require(*self.ids)
        with self.registry._lock:
            if self.dirty or self.closed or self.scope.closed:
                return
            if any(cid not in pool for cid in self.ids) or any(
                self.registry._entries.get((cid, pool._surface)) is not entry
                for cid, entry in zip(self.ids, desired, strict=True)
            ):
                self.dirty = True
                return
        cleanup = self.setup(values)
        if cleanup is not None and not callable(cleanup):
            raise TypeError("setup 应返回同步清理函数或 None")
        self.bindings, self.cleanup = desired, cleanup


class BoundResource:
    """宿主已创建的资源随授权或实现失效而关闭，不会自行重建。"""

    def __init__(self, ctx, cap_id: str, cleanup: Cleanup):
        self.plugin = ctx.plugin
        self._registry = ctx.registry
        self._key = (cap_id, ctx.surface)
        self._check = getattr(ctx, "check_access", None)
        self._cleanup = cleanup
        scope = getattr(ctx, "scope", None) or ctx.registry.scope_for(ctx.plugin, ctx.surface)
        with self._registry._lock:
            if self._check:
                self._check()
            self.close = scope.on_dispose(self._release)
            if self._check:
                self._registry._effects.setdefault(self._key, {})[self] = None

    def refresh(self):
        if self._check is None:
            return
        try:
            self._check()
        except PermissionError:
            self.close()

    def _release(self):
        with self._registry._lock:
            group = self._registry._effects.get(self._key)
            if group is not None:
                group.pop(self, None)
                if not group:
                    del self._registry._effects[self._key]
        self._cleanup()
