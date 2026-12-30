# -*- coding: utf-8 -*-
"""按 executor.kind 选择子代理执行器。外部工厂收到 executor_spec 和 worker 构造参数。

适配器可继承 SubAgentExecutor，复用 Qt 生命周期、权限应答、线程收件箱和历史检查点。
注册时传入拥有该工厂的插件名，宿主在卸载时移除该插件的注册。
"""
from __future__ import annotations

import threading
from typing import Any, Callable, Dict, Optional

from drifox_zero import turns
from loguru import logger

BUILTIN_KIND = "builtin"


class SubAgentExecutorRegistry:
    """executor kind → 执行器类（或工厂）。单例。"""

    reload_fields = ("_factories",)

    def __init__(self) -> None:
        self._factories: Dict[str, tuple[str, Callable[..., Any]]] = {}
        self._lock = threading.Lock()

    # ── 注册 ──

    def register(self, factory, *, source: str) -> bool:
        kind = getattr(factory, "id", "")
        if not source.startswith("plugin:") or kind != str(kind).strip().lower():
            raise ValueError("执行器需要来源及规范的小写标识")
        return self._add(kind, factory, source.removeprefix("plugin:"))

    def unregister_source(self, source: str) -> int:
        return self.unregister_plugin(source.removeprefix("plugin:"))

    def _add(self, kind: str, factory: Callable[..., Any], plugin_name: str) -> bool:
        """注册执行器工厂。``kind`` 为小写标识（builtin 保留，不允许覆盖）。"""
        kind = str(kind or "").strip().lower()
        if not plugin_name.strip():
            raise ValueError("执行器必须声明所属插件")
        if not kind:
            raise ValueError("executor kind 不能为空")
        if kind == BUILTIN_KIND:
            raise ValueError("builtin 执行器由主程序提供，不可覆盖")
        if not callable(factory):
            raise TypeError("executor factory 必须可调用")
        with self._lock:
            prev = self._factories.get(kind)
            self._factories[kind] = (plugin_name, factory)
        if prev is not None and prev[0] != plugin_name:
            logger.info(
                f"[SubAgentExecutorRegistry] '{kind}' 提供方由 {prev[0] or '内置'} 切换为 {plugin_name or '未署名'}"
            )
        return True

    def unregister(self, kind: str) -> bool:
        with self._lock:
            return self._factories.pop(str(kind or "").strip().lower(), None) is not None

    def unregister_plugin(self, plugin_name: str) -> int:
        """摘除某插件注册的全部执行器（插件卸载/热重载）。"""
        if not plugin_name:
            return 0
        removed = 0
        with self._lock:
            for kind in [k for k, (owner, _) in self._factories.items() if owner == plugin_name]:
                self._factories.pop(kind, None)
                removed += 1
        return removed

    # ── 查询 ──

    @turns.reader
    def has(self, kind: str) -> bool:
        with self._lock:
            return str(kind or "").strip().lower() in self._factories

    @turns.reader
    def kinds(self) -> list:
        with self._lock:
            return sorted(self._factories)

    @turns.reader
    def get_factory(self, kind: str) -> Optional[Callable[..., Any]]:
        with self._lock:
            entry = self._factories.get(str(kind or "").strip().lower())
        return entry[1] if entry else None

    # ── 单例 ──

    @staticmethod
    def get_instance() -> "SubAgentExecutorRegistry":
        global _instance
        if _instance is not None:
            return _instance
        with _instance_lock:
            if _instance is None:
                _instance = SubAgentExecutorRegistry()
            return _instance


_instance: Optional[SubAgentExecutorRegistry] = None
_instance_lock = threading.Lock()


def create_executor(
    fallback_cls: type,
    executor_spec: Optional[Dict[str, Any]] = None,
    **kwargs: Any,
) -> Any:
    kind = ""
    if isinstance(executor_spec, dict):
        kind = str(executor_spec.get("kind") or "").strip().lower()
    if not kind or kind == BUILTIN_KIND:
        return fallback_cls(**kwargs)

    factory = SubAgentExecutorRegistry.get_instance().get_factory(kind)
    if factory is None:
        raise ValueError(f"子代理执行器 {kind!r} 未注册")
    return factory(executor_spec=dict(executor_spec or {}), **kwargs)
