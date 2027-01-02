"""统一事件流管理。入口只装配已声明的契约，不创建后台任务。"""


def register_system(services):
    from drifox_zero.capabilities.contributions import publish_contracts

    publish_contracts(services, "event.implementation.register")
    from ..bindings import operation

    if services.surface == "runtime":
        services.provide("activity_feed", operation("event.activity_feed"))
        services.provide("activity_feed_api", operation("event.activity_feed_api"))
        services.provide("activity_table", operation("event.activity_table"))
        services.provide("conversation_activity", operation("event.conversation_activity"))
        services.provide("event_types", operation("event.event_types"))
        services.provide("run_events", operation("event.run_events"))
        services.provide("view_events", operation("event.view_events"))
        services.provide("session_intents", operation("event.session_intents"))
        services.provide("session_events", operation("event.session_events"))
        services.provide("session_events_api", operation("event.session_events_api"))
