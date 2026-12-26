# -*- coding: utf-8 -*-
"""按 surface 幂等注册能力 provider。

调用点：ToolExecutor._execute_registered_tool（tool）/ MainWidget._build_ui_services（ui）。
provider 是 host 无关的纯函数，因此只需注册一次，不随窗口重复。
"""

from __future__ import annotations

from contextlib import ExitStack
from threading import RLock

from app.plugins.capabilities.registry import CapabilityRegistry

_lock = RLock()
_READY: dict[str, object] = {"ui": False, "tool": False}


def ensure_registered(surface: str) -> None:
    if _READY.get(surface) is CapabilityRegistry.get_instance()._bootstrap_token:
        return
    if surface == "tool":
        from app.plugins.capabilities.providers import tool_core

        installers = (tool_core.register,)
    elif surface == "ui":
        from app.plugins.capabilities.providers import history_core, mcp_core, platform, title_core, ui_core

        installers = (
            ui_core.register,
            history_core.register,
            title_core.register,
            platform.register_ui,
            mcp_core.register,
        )
    else:
        raise ValueError(f"未知 surface: {surface}")
    # 模块导入和依赖回调在引导锁外。并发首次访问只执行一次整组注册。
    with ExitStack() as cleanup, _lock:
        registry = CapabilityRegistry.get_instance()
        token = registry._bootstrap_token
        if _READY.get(surface) is token:
            return
        with registry.registration_batch(cleanup=cleanup) as batch:
            for install in installers:
                install(batch)
        _READY[surface] = token


def reset_bootstrap() -> None:
    """显式全量重载时重新注册内置能力。"""
    with _lock:
        _READY["ui"] = False
        _READY["tool"] = False
