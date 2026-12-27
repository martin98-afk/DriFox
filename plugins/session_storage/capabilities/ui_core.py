"""会话存储在窗口上下文中的能力。"""

from __future__ import annotations

from typing import Any


def _storage_db(host: Any, ctx: Any):
    """通用数据库执行权限：受限代理（表名须 ``plugin_<name>_`` 前缀）。"""
    from .db_guard import PluginDBProxy

    return PluginDBProxy(getattr(ctx, "plugin", "") or "", check_access=getattr(ctx, "check_access", None))


def register(registry) -> None:
    registry.register("storage.db", _storage_db, surface="ui", owner="session_storage")
