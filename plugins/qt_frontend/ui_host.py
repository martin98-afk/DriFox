# -*- coding: utf-8 -*-
"""能力池宿主代理 UIHost（P4b）：进程唯一，动态转发当前活跃对话窗口。

动机：能力池原以 ``host=打开该池的窗口实例`` 建池，并每窗口缓存一份
（``_cap_pool_cache``）。统一会话后 UI 壳唯一，窗口重建后旧池固化的 host
已销毁（能力面静默返空），且每窗口一份池重复建池。

做法：
  - ``UIHost`` 属性访问动态转发给 ``resolve.active_main_widget()``（当前活跃窗口）；
  - 能力池进程一份（``get_ui_pool``），providers 读窗口私有属性的代码零改动；
  - 窗口/会话切换后 provider 闭包（多数已走 ``_resolve_active_host``）实时解析。
"""
from __future__ import annotations

from typing import Any


class UIHost:
    """能力池宿主代理：属性访问转发到当前活跃对话窗口。

    允许实例属性（无 __slots__）：``state.kv`` 等 provider 会写 ``host._cap_kv``，
    落在 UIHost 自身 ``__dict__`` 即进程级能力状态（不再写进某个窗口）。
    """

    @staticmethod
    def _current() -> Any:
        try:
            from .dependencies import extensions_capabilities

            return extensions_capabilities.active_main_widget()
        except Exception:
            return None

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__") and name.endswith("__"):
            raise AttributeError(name)
        win = self._current()
        if win is None:
            raise AttributeError(name)
        return getattr(win, name)

    def __bool__(self) -> bool:
        return True

    def __repr__(self) -> str:
        return "<UIHost>"


_ui_host: UIHost | None = None
_ui_pool = None


def get_ui_host() -> UIHost:
    """进程唯一 UIHost 实例。"""
    global _ui_host
    if _ui_host is None:
        _ui_host = UIHost()
    return _ui_host


def get_ui_pool():
    """进程唯一的全量 UI 能力池（host=UIHost）；构建失败返回 None。"""
    global _ui_pool
    if _ui_pool is not None:
        return _ui_pool
    try:
        from drifox_zero.capabilities.bootstrap import ensure_registered
        from drifox_zero.capabilities.registry import CapabilityRegistry

        ensure_registered("ui")
        _ui_pool = CapabilityRegistry.get_instance().build_pool(
            surface="ui", host=get_ui_host(), plugin=""
        )
    except Exception:
        return None
    return _ui_pool


def reset_ui_pool() -> None:
    """测试用：丢弃进程池缓存。"""
    global _ui_pool
    _ui_pool = None
