"""按需公开契约成员，保留实例和注册表的所有权。"""


def register(services):
    publish_module = services.local_interfaces(register)
    publish_module(
        "activity_feed", "..activity_feed", "publish", "EV_CONVERSATION_ACTIVITY", "activity_bus", "snapshot", "public_event"
    )
    publish_module("conversation_activity", "..activity", "ActivityRow", "ActivityState")
    publish_module(
        "run_events",
        "..events",
        "ERROR",
        "PERMISSION_DECIDED",
        "PERMISSION_REQUESTED",
        "QUESTION_ANSWERED",
        "QUESTION_REQUESTED",
        "RUN_FINISHED",
        "RUN_STOPPED",
        "SESSION_REMOVED",
    )
    publish_module(
        "session_events", "..session_events", "command_listener", "context_messages", "listeners", "invoke", "valid"
    )
    publish_module(
        "event_types",
        "..events",
        "ACTIVITY_CHANGED",
        "CONTEXT_ACTIVITY",
        "CONTEXT_UPDATED",
        "ERROR",
        "MESSAGES_UPDATED",
        "PERMISSION_DECIDED",
        "PERMISSION_REQUESTED",
        "QUESTION_ANSWERED",
        "QUESTION_REQUESTED",
        "REASONING",
        "RUN_FINISHED",
        "RUN_STARTED",
        "RUN_STOPPED",
        "SESSION_REMOVED",
        "OUTPUT_PHASE_FINISHED",
        "STREAM_CHUNK",
        "STREAM_STARTED",
        "SUBAGENT_MAIL_DELIVERED",
        "SUBAGENT_MAIL_UPDATED",
        "TOOL_FINISHED",
        "TOOL_STARTED",
    )
    publish_module("activity_feed_api", "..activity_feed", "publish", "tool_summary")
    publish_module(
        "session_intents", "..session_events", "handles", "dispatch_command", "pending", "idle", "reject", "valid"
    )
    publish_module(
        "view_events", "..view_events", "SESSION_REMOVED", "interaction", "routing", "accepts_receipt", "terminal"
    )
    publish_module("session_events_api", "..session_events", "TurnEvents", "TurnSignals", "valid")
    publish_module("activity_table", "..activity", "ActivityListener", "ActivityRow", "ActivityTable")
