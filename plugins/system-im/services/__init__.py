"""独立于设置卡的网关服务。引擎撤销会话能力时先撤回下游平台，再断开网关。"""


def register_services(pool):
    def publish(ready):
        from .core.group_history import get_group_history_store
        from .core.platforms import platforms
        from .gateway import GatewayService

        service = GatewayService.get_instance()
        # 每次激活只借用这一代的能力。设置页重载不触碰消息投递或平台注册。
        service._capabilities = pool
        ready.on_dispose(lambda: setattr(service, "_capabilities", None))
        ready.on_dispose(service.shutdown)
        ready.provide("service.system-im:register_platform", service.register_platform)
        ready.provide("service.system-im:send", service.send_to_platform)
        ready.provide("service.system-im:sessions", service.list_platform_sessions)
        ready.provide("service.system-im:platforms", service.list_platforms)
        ready.provide("service.system-im:control", service.control)
        ready.provide("service.system-im:legacy_controls", service.legacy_controls)
        ready.provide("service.system-im:group_history", get_group_history_store)

        def capture_group(*args, **kwargs):
            return get_group_history_store().capture(*args, **kwargs)

        capture_group.supports_account_key = True
        ready.provide("service.system-im:capture_group", capture_group)
        ready.provide(
            "service.system-im:platform_labels",
            lambda: [(item.platform_id, item.display_name) for item in platforms.list_platforms()],
        )

        events = ready.branch("ui.events")
        subscribe = events["ui.events"]()["subscribe"]
        subscribe("plugin.config.changed", service.on_config_changed)
        subscribe("plugin.component.stopping", service.on_component_stopping)
        subscribe("plugin.component.ready", service.on_component_ready)
        subscribe("plugin.runtime.ready", lambda _: service.sync_platforms())
        if ready["plugin.config.read"]("service_enabled", True):
            service.start()

    pool.inject(["session.background", "ui.events", "plugin.config.read"], publish)
