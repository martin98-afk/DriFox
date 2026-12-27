"""会话存储在工具上下文中的能力。"""

from __future__ import annotations

from typing import Any


def _storage_db(host: Any, ctx: Any):
    """通用数据库执行权限（与 ui_core 同一受限代理实现）。"""
    from .db_guard import PluginDBProxy

    return PluginDBProxy(getattr(ctx, "plugin", "") or "", check_access=getattr(ctx, "check_access", None))


def register(registry) -> None:
    registry.register("storage.db", _storage_db, surface="tool", owner="session_storage")
