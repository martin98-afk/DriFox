"""旧 platform.* 能力的兼容别名。平台行为由服务发布者实现。"""

from ..gateway.base import SendResult


def im_action(name):
    from drifox_zero.sdk import pool_for

    if name not in {"send", "control", "sessions", "platforms", "group_history", "legacy_controls"}:
        raise ValueError("未知的旧平台接口")
    cid = f"service.system-im:{name}"
    pool = pool_for(surface="ui")
    if pool is None or cid not in pool:
        raise RuntimeError("IM 网关插件未加载")
    return pool[cid]


def get_platform_manager():
    """兼容旧版平台登录页，只返回 IM 提供的启停和状态接口。"""
    try:
        return im_action("legacy_controls")()
    except (RuntimeError, PermissionError):
        return None


def _forward(name, unavailable):
    def provider(host):
        def call(*args, **kwargs):
            try:
                return im_action(name)(*args, **kwargs)
            except Exception as exc:
                return unavailable(str(exc))
        return call
    return provider


def register_ui(registry):
    register = registry.register
    send = _forward("send", lambda e: SendResult(success=False, error=e))
    control = _forward("control", lambda e: {"ok": False, "error": e})
    register("platform.send", send, surface="ui", owner="core:platform")
    register("platform.control", control, surface="ui", owner="core:platform")
    register("platform.read", _forward("sessions", lambda _: []), surface="ui", owner="core:platform")
    register("platform.read", _forward("platforms", lambda _: []), surface="ui", owner="core:platform",
             legacy_key="list_platforms")


def legacy_platforms():
    """列出通过 gateways 组件注册的旧适配器，不暴露可写注册表。"""
    from ..registries.gateway_platform_registry import GatewayPlatformRegistry

    return GatewayPlatformRegistry.get_instance().list_platforms()


def legacy_platform(platform_id):
    from ..registries.gateway_platform_registry import GatewayPlatformRegistry

    return GatewayPlatformRegistry.get_instance().get(platform_id)
