# -*- coding: utf-8 -*-
"""IM 网关通过能力池发布平台服务，设置卡与服务共用插件生命周期。"""

from __future__ import annotations

from typing import Any, Optional

from loguru import logger

from .core_loader import load_core, load_root_module
from app.plugins.sdk import pool_for

from .settings_card import ImGatewaySettingsCard

_PLUGIN_NAME = "system-im"
_service: Optional[Any] = None
_binding = None


def _ensure_service() -> Optional[Any]:
    """构造（或复用）GatewayService（进程级单例）。"""
    global _service
    if _service is not None:
        return _service
    try:
        load_core()
        service_mod = load_root_module("service")
        _service = service_mod.GatewayService.get_instance()
    except Exception as e:  # noqa: BLE001 - 服务起不来不拖垮宿主设置页
        logger.error(f"[{_PLUGIN_NAME}] GatewayService 初始化失败: {e}", exc_info=True)
        return None
    return _service


def _publish(ready):
    service = _ensure_service()
    if service is None:
        raise RuntimeError("IM 服务不可用")
    from system_im_core.group_history import get_group_history_store

    ready.on_dispose(service.shutdown)
    ready.provide("service.system-im:register_platform", service.register_platform)
    ready.provide("service.system-im:send", service.send_to_platform)
    ready.provide("service.system-im:sessions", service.list_platform_sessions)
    ready.provide("service.system-im:platforms", service.list_platforms)
    ready.provide("service.system-im:control", service.control)
    ready.provide("service.system-im:legacy_controls", service.legacy_controls)
    ready.provide("service.system-im:group_history", get_group_history_store)

    events = pool_for(plugin=_PLUGIN_NAME, surface="ui").branch("ui.events")
    ready.on_dispose(events.close)
    subscribe = events["ui.events"]()["subscribe"]
    subscribe("plugin.config.changed", service.on_config_changed)
    subscribe("plugin.component.stopping", service.on_component_stopping)
    subscribe("plugin.component.ready", service.on_component_ready)
    subscribe("plugin.runtime.ready", lambda _: service.sync_platforms())
    subscribe("plugin.host.stopping", lambda _: service.shutdown())
    if ready["plugin.config.read"]("service_enabled", True):
        service.start()


def register_ui(registry) -> None:
    global _binding
    pool = pool_for(plugin=_PLUGIN_NAME, surface="ui")
    if pool is not None and _binding is None:
        _binding = pool.inject(["session.background", "ui.events", "plugin.config.read"], _publish)

    try:
        registry.register_settings_card(
            _PLUGIN_NAME,
            "im_gateway",
            "即时通讯网关",
            ImGatewaySettingsCard,
            section="plugins",
            priority=20,
            metadata={"description": "IM 服务开关与平台在线状态"},
        )
    except Exception as e:  # noqa: BLE001 - 注册失败不拖垮宿主设置页
        logger.warning(f"[{_PLUGIN_NAME}] 设置卡注册失败: {e}")


def unload_ui(registry=None) -> None:
    global _binding, _service
    stop, _binding = _binding, None
    if stop:
        stop()
    _service = None
