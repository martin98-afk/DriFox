"""本插件发布的进程内接口。实现按需加载，跨插件只能取得逐项列出的成员。"""


def _deployer(*args, **kwargs):
    from ..net.edgeone_deployer import EdgeOneDeployer

    return EdgeOneDeployer.get_instance(*args, **kwargs)


def _oauth(*args, **kwargs):
    from ..mcp_oauth import McpOAuthManager

    return McpOAuthManager.get_instance(*args, **kwargs)


def _sync(*args, **kwargs):
    from ..sync.config_sync import ConfigSyncService

    return ConfigSyncService.get_instance(*args, **kwargs)


def register(services):
    publish_module = services.local_interfaces(register)
    publish_module("desktop_gateway", "..local_service.desktop", "bind", "enabled_changed", "port_changed", "running")
    publish_module("desktop_power", "..system.desktop_power", "restore", "apply", "release")
    services.provide("deployer", _deployer)
    services.provide("oauth", _oauth)
    publish_module(
        "mcp_authorization",
        "..mcp_oauth.desktop",
        "owner",
        "authorized",
        "authorizing",
        "authorize",
        "cancel",
        "revoke_confirmed",
    )
    publish_module("share_publication", "..net.edgeone_deployer", "publish_page", "link_duration_seconds")
    services.provide("sync", _sync)
    publish_module(
        "personal_sync", "..sync.desktop", "identity", "profile", "login_options", "subscribe", "login",
        "save_nickname", "set_auto", "request_sync", "disconnect", "resume", "shutdown",
    )
    publish_module("cloud_settings", "..sync.config_sync", "auto_enable_if_bound")
    publish_module("gateway_platform", "..contracts.gateway_platform", "GatewayPlatformDef")
    publish_module("gateway_platform_registry", "..registries.gateway_platform_registry", "GatewayPlatformRegistry")
    publish_module("group_history", "..gateway.group_history", "get_group_history_store")
    publish_module(
        "local_service",
        "..local_service",
        "LLMAPIService",
        "get_llm_api_service",
        "is_service_running",
        "stop_llm_api_service",
    )
    publish_module("lock_screen_remote", "..system.lock_screen_remote", "get_lock_screen_remote_manager")
    publish_module("meta_recorder", "..sync.meta_recorder", "bind_settings", "get_bound_recorder")
    publish_module("platform", "..capabilities.platform", "get_platform_manager", "legacy_platform", "legacy_platforms")
    publish_module(
        "platforms",
        "..gateway.base",
        "BasePlatformAdapter",
        "ChatInfo",
        "MessageEvent",
        "MessageHandler",
        "MessageType",
        "SendResult",
        "get_cache_dir",
        "get_gateway_data_dir",
    )
    publish_module("provider", "..mcp_oauth.provider", "probe_authorized", build_probe_request="_build_probe_request")
    publish_module("provider_vault", "..sync.provider_vault", "VAULT")
    publish_module(
        "repository",
        "..sync.repository",
        "SyncError",
        "authorize",
        "login_available",
        "restore_providers",
        "sync_providers",
    )
    publish_module("session_handler", "..local_service.session_handler", "APISessionHandler")
