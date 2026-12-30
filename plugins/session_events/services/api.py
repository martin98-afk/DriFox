"""按需公开契约成员，保留实例和注册表的所有权。"""

from drifox_zero.application import exports


def _activity_feed():
    from .. import activity_feed

    return exports(activity_feed, "publish", "EV_CONVERSATION_ACTIVITY", "activity_bus", "snapshot")


def _conversation_activity():
    from .. import activity

    return exports(activity, "ActivityRow", "ActivityState")


def _run_events():
    from .. import events

    return exports(
        events,
        "ERROR",
        "PERMISSION_DECIDED",
        "PERMISSION_REQUESTED",
        "QUESTION_ANSWERED",
        "QUESTION_REQUESTED",
        "RUN_FINISHED",
        "RUN_STOPPED",
        "SESSION_REMOVED",
    )


def _session_events():
    from .. import session_events

    return exports(session_events, "command_listener", "context_messages", "listeners", "invoke", "valid")


def _event_types():
    from .. import events

    return exports(
        events,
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
        "STREAM_CHUNK",
        "STREAM_STARTED",
        "SUBAGENT_MAIL_DELIVERED",
        "SUBAGENT_MAIL_UPDATED",
        "TOOL_FINISHED",
        "TOOL_STARTED",
    )


def _activity_feed_api():
    from .. import activity_feed

    return exports(activity_feed, "publish", "tool_summary")


def _session_events_api():
    from .. import session_events

    return exports(session_events, "TurnEvents", "TurnSignals", "valid")


def _activity_table():
    from .. import activity

    return exports(activity, "ActivityListener", "ActivityRow", "ActivityTable")


def register(services):
    services.interface("activity_feed", _activity_feed)
    services.interface("conversation_activity", _conversation_activity)
    services.interface("run_events", _run_events)
    services.interface("session_events", _session_events)
    services.interface("event_types", _event_types)
    services.interface("activity_feed_api", _activity_feed_api)
    services.interface("session_events_api", _session_events_api)
    services.interface("activity_table", _activity_table)
