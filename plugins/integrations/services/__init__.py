"""云同步和旧平台能力。IM 的连接、消息与平台注册仍由 system-im 按依赖启停。"""


def register_system(services):
    from drifox_zero.loaders.registration import publish

    publish(services)
    if services.surface == "runtime":
        from .api import register as register_api

        register_api(services)
        return

    if services.surface == "ui":
        from ..capabilities import net_sync, platform

        services.register("sync.register", net_sync.sync_register)
        platform.register_ui(services)
