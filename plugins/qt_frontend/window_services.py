# -*- coding: utf-8 -*-
"""作用域级插件服务槽 — 插件把「绑定某个会话/作用域的对象」注册进来，主程序按作用域取用。

与 ``UIPluginRegistry.register_service`` 的分工：那个是全局单实例（无作用域语义，
如会话卡服务）；本表按 ``scope``（统一会话架构下的 session_id；旧称 window_id，
迁移期作为兼容别名同义）分桶，天然支持多会话各持一份实例。

主程序侧只认「key + scope」这两个参数，不认识任何具体业务；key 由插件定义。
未注册时 ``get`` 返回 None，调用方按「插件未加载」降级。
"""

from __future__ import annotations

import threading
from typing import Any, Dict, List, Optional, Tuple

from loguru import logger

class WindowServiceRegistry:
    """key → (plugin_name, instance)，分「全局」与「按作用域」两层。

    作用域键 ``scope`` 是权威键；``window_id`` 参数保留为兼容别名（二者同一桶）。
    """

    def __init__(self) -> None:
        self._global: Dict[str, Tuple[str, Any]] = {}
        self._by_scope: Dict[str, Dict[str, Tuple[str, Any]]] = {}
        # 旧名只读兼容：迁移期外部代码若直接摸 _by_window 仍然是指向同一字典
        self._by_window = self._by_scope
        self._lock = threading.Lock()

    # ── 写入 ──

    def register(
        self,
        key: str,
        instance: Any,
        plugin_name: str = "",
        window_id: str = "",
        *,
        scope: str = "",
    ) -> None:
        """注册服务。``scope``（或兼容别名 ``window_id``）为空表示全局（跨作用域共用一个实例）。"""
        if not key:
            return
        scope_key = scope or window_id
        entry = (plugin_name, instance)
        prev: Optional[Tuple[str, Any]] = None
        with self._lock:
            if scope_key:
                self._by_scope.setdefault(scope_key, {})[key] = entry
            else:
                prev = self._global.get(key)
                self._global[key] = entry
        if prev is not None and prev[0] != plugin_name:
            logger.info(f"[WindowServices] '{key}' 提供方由 {prev[0] or '内置'} 切换为 {plugin_name or '内置'}")

    def unregister(self, key: str, instance: Any, *, scope: str = "") -> bool:
        """只撤销指定实例的注册。迟到的旧视图清理不能移除已接管的服务。"""
        with self._lock:
            bucket = self._by_scope.get(scope) if scope else self._global
            if not bucket or key not in bucket or bucket[key][1] is not instance:
                return False
            del bucket[key]
            if scope and not bucket:
                self._by_scope.pop(scope, None)
            return True

    def unregister_plugin(self, plugin_name: str) -> List[Any]:
        """摘除某插件注册的全部服务（插件卸载/热重载）。

        Returns:
            被摘除的实例列表，供调用方做业务收尾（停线程/取消任务）。
        """
        removed: List[Any] = []
        with self._lock:
            for key in [k for k, (owner, _) in self._global.items() if owner == plugin_name]:
                removed.append(self._global.pop(key)[1])
            for scope_key in list(self._by_scope.keys()):
                bucket = self._by_scope[scope_key]
                for key in [k for k, (owner, _) in bucket.items() if owner == plugin_name]:
                    removed.append(bucket.pop(key)[1])
                if not bucket:
                    self._by_scope.pop(scope_key, None)
        return removed

    def drop_scope(self, scope: str) -> List[Any]:
        """摘掉某作用域的全部服务（会话关闭/切换清理）。返回被摘除的实例列表。"""
        if not scope:
            return []
        with self._lock:
            bucket = self._by_scope.pop(scope, None) or {}
        return [inst for _, inst in bucket.values()]

    def drop_window(self, window_id: str) -> List[Any]:
        """兼容别名（旧 window_id 语义）：转发 ``drop_scope``。"""
        return self.drop_scope(window_id)

    # ── 读取 ──

    def get(self, key: str, window_id: str = "", *, scope: str = "") -> Optional[Any]:
        """按作用域取服务：作用域桶优先，回退全局；都没有返回 None。"""
        if not key:
            return None
        scope_key = scope or window_id
        with self._lock:
            if scope_key:
                bucket = self._by_scope.get(scope_key)
                if bucket and key in bucket:
                    return bucket[key][1]
            entry = self._global.get(key)
        return entry[1] if entry else None

    def keys(self) -> List[str]:
        with self._lock:
            found = set(self._global)
            for bucket in self._by_scope.values():
                found.update(bucket)
        return sorted(found)

_instance: Optional[WindowServiceRegistry] = None
_instance_lock = threading.Lock()

def get_window_services() -> WindowServiceRegistry:
    """进程级单例。"""
    global _instance
    if _instance is not None:
        return _instance
    with _instance_lock:
        if _instance is None:
            _instance = WindowServiceRegistry()
        return _instance
