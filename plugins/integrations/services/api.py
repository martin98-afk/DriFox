"""本插件发布的进程内接口。实现按需加载，跨插件只能取得逐项列出的成员。"""

from drifox_zero.application import exports


def _deployer(*args, **kwargs):
    from ..net.edgeone_deployer import EdgeOneDeployer

    return EdgeOneDeployer.get_instance(*args, **kwargs)


def _oauth(*args, **kwargs):
    from ..mcp_oauth import McpOAuthManager

    return McpOAuthManager.get_instance(*args, **kwargs)


def _sync(*args, **kwargs):
    from ..sync.config_sync import ConfigSyncService

    return ConfigSyncService.get_instance(*args, **kwargs)


def _cloud_settings():
    from ..sync import config_sync

    return exports(config_sync, "auto_enable_if_bound")


def _gateway_platform():
    from ..contracts import gateway_platform

    return exports(gateway_platform, "GatewayPlatformDef")


def _gateway_platform_registry():
    from ..registries import gateway_platform_registry

    return exports(gateway_platform_registry, "GatewayPlatformRegistry")


def _group_history():
    from ..gateway import group_history

    return exports(group_history, "get_group_history_store")


def _local_service():
    from .. import local_service

    return exports(local_service, "LLMAPIService", "get_llm_api_service", "is_service_running", "stop_llm_api_service")


def _lock_screen_remote():
    from ..system import lock_screen_remote

    return exports(lock_screen_remote, "get_lock_screen_remote_manager")


def _meta_recorder():
    from ..sync import meta_recorder

    return exports(meta_recorder, "bind_settings", "get_bound_recorder")


def _platform():
    from ..capabilities import platform

    return exports(platform, "get_platform_manager", "legacy_platform", "legacy_platforms")


def _platforms():
    from ..gateway import base

    return exports(
        base,
        "BasePlatformAdapter",
        "ChatInfo",
        "MessageEvent",
        "MessageHandler",
        "MessageType",
        "SendResult",
        "get_cache_dir",
        "get_gateway_data_dir",
    )


def _provider():
    from ..mcp_oauth import provider

    return exports(provider, "probe_authorized", build_probe_request="_build_probe_request")


def _provider_vault():
    from ..sync import provider_vault

    return exports(provider_vault, "VAULT")


def _repository():
    from ..sync import repository

    return exports(repository, "SyncError", "authorize", "login_available", "restore_providers", "sync_providers")


def _session_handler():
    from ..local_service import session_handler

    return exports(session_handler, "APISessionHandler")


def register(services):
    services.provide("deployer", _deployer)
    services.provide("oauth", _oauth)
    services.provide("sync", _sync)
    services.interface("cloud_settings", _cloud_settings)
    services.interface("gateway_platform", _gateway_platform)
    services.interface("gateway_platform_registry", _gateway_platform_registry)
    services.interface("group_history", _group_history)
    services.interface("local_service", _local_service)
    services.interface("lock_screen_remote", _lock_screen_remote)
    services.interface("meta_recorder", _meta_recorder)
    services.interface("platform", _platform)
    services.interface("platforms", _platforms)
    services.interface("provider", _provider)
    services.interface("provider_vault", _provider_vault)
    services.interface("repository", _repository)
    services.interface("session_handler", _session_handler)
