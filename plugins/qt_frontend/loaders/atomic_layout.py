"""可选纯布局 UI 试载：上一代作用域和实例直到候选布局通过才退役。"""

from __future__ import annotations

import importlib.util
import sys
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

from loguru import logger

from drifox_zero.capabilities.bootstrap import ensure_registered
from drifox_zero.capabilities.injection import after_deferred_injections
from drifox_zero.capabilities.registry import CapabilityRegistry
from drifox_zero.loaders._entrypoint import call_entry, check_health, execute_entry

from .webview_imports import bind_ui_webview_imports, restore_ui_package, retire_ui_package

LAYOUT = "service.desktop-studio:layout"


@dataclass
class MountedLayout:
    lease: object = None
    scope: object = None


class LayoutRegistration:
    """只登记一份布局计划，不直接修改正式 UI 注册表。"""

    def __init__(self):
        self.plan = None

    def mount_layout(self, steps, *, widgets=None, health=None):
        if self.plan is not None:
            raise ValueError("事务布局入口只能登记一份布局")
        self.plan = (steps, widgets, health)


def load(registry, name, path, spec, entry_code, previous):
    from PyQt5.QtCore import QThread
    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None or QThread.currentThread() is not app.thread():
        raise RuntimeError("事务布局只允许在 Qt 主线程试载")
    records = registry.__dict__.setdefault("_atomic_layouts", {})
    old = records.get(name)
    old_module = previous.get(spec.name)
    if old_module is not None and old is None:
        raise ValueError("普通 UI 入口切换到事务布局前请先停用插件")
    ensure_registered("ui")
    caps = CapabilityRegistry.get_instance()
    if registry.__dict__.get("_atomic_layout_token") is not None:
        raise RuntimeError("另一事务布局正在试载或退役")
    token = object()
    registry._atomic_layout_token = token
    cleanup = ExitStack()
    candidate = MountedLayout()
    rollback = None
    module = None
    published = False
    retired = False
    try:
        with caps.stage_reload(name, cleanup, surface="ui") as publish:
            candidate.scope = caps.scope_for(name, "ui")
            importlib.invalidate_caches()
            retire_ui_package(name)
            retired = True
            module = importlib.util.module_from_spec(spec)
            if sys.modules.setdefault(spec.name, module) is not module:
                raise RuntimeError("候选 UI 模块名被占用")
            bind_ui_webview_imports(module, Path(spec.origin).parent, owner=name)
            execute_entry(entry_code, module)
            if callable(getattr(module, "unload_ui", None)):
                raise ValueError("事务布局不接受独立 unload_ui；组件资源应跟随布局生命周期")
            registration = LayoutRegistration()
            call_entry(module.register_ui, registration)
            if registration.plan is None:
                raise ValueError("事务布局入口需要 registry.mount_layout")
            steps, widgets, health = registration.plan
            check_health(module)
            pool = caps.build_pool(surface="ui", host=None, plugin=name)
            if pool.status(LAYOUT) not in ("available", "unavailable"):
                raise PermissionError("布局服务未授权")

            # 正在显示的上一代在试载期间只暂存控件，作用域与原回调仍有效。
            staged = None
            service = None
            if LAYOUT in pool:
                service = pool[LAYOUT]
                staged, rollback = service(
                    "stage", token, old.lease if old else None, steps, widgets=widgets, health=health
                )
                candidate.lease = staged
                pool.on_dispose(staged)
            elif old is not None and old.lease is not None:
                raise RuntimeError("布局服务尚未就绪，保留上一代")

            def setup(ready):
                nonlocal staged
                if staged is not None and ready[LAYOUT] is service:
                    lease, staged = staged, None
                else:
                    if staged is not None:
                        staged()
                        staged = None
                    lease = ready[LAYOUT]("mount", steps, widgets=widgets, health=health, validate=True)
                candidate.lease = lease

                def release():
                    try:
                        lease()
                    finally:
                        if candidate.lease is lease:
                            candidate.lease = None

                return release

            pool.inject(LAYOUT, setup)
            if sys.modules.get(spec.name) is not module:
                raise RuntimeError("候选 UI 入口在试载时被替换")
            with publish():
                records[name] = candidate
            published = True
        registry._plugin_paths[name] = str(path)
        registry._loaded_plugins.add(name)
        try:
            registry._ui_signatures[name] = registry._compute_ui_signature(path)
        except Exception:
            pass
        logger.debug(f"[UIPluginRegistry] 已提交事务布局: {name}")
        return True
    except BaseException as exc:
        if not published:
            try:
                if rollback is not None:
                    rollback()
            finally:
                if records.get(name) is candidate:
                    if old is None:
                        records.pop(name, None)
                    else:
                        records[name] = old
                if retired:
                    retire_ui_package(name)
                    if sys.modules.get(spec.name) is module:
                        sys.modules.pop(spec.name, None)
                    if (
                        old_module is not None
                        and records.get(name) is old
                        and old is not None
                        and not old.scope.closed
                    ):
                        restore_ui_package(name, old_module, previous)
        if isinstance(exc, SystemExit):
            raise RuntimeError("事务布局试载请求退出") from exc
        raise
    finally:
        # 与普通 UI loader 一致：注册锁释放后再退休作用域及启动已发布的依赖。
        # 退役回调可能重入 UI loader，直到清理结束都不允许开启另一试载。
        def finish():
            try:
                cleanup.close()
            finally:
                if registry.__dict__.get("_atomic_layout_token") is token:
                    registry.__dict__.pop("_atomic_layout_token")

        after_deferred_injections(name, finish)
