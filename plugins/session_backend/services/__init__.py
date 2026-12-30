def _update_setting(*args, **kwargs):
    from .view import update_setting

    return update_setting(*args, **kwargs)


def _observe(*args, **kwargs):
    from .view import observe

    return observe(*args, **kwargs)


def _open_client(*args, **kwargs):
    from .view import open_client

    return open_client(*args, **kwargs)


def _command(*args, **kwargs):
    from .clients import command

    return command(*args, **kwargs)


def _state(*args, **kwargs):
    from .clients import state

    return state(*args, **kwargs)


def _subscribe(*args, **kwargs):
    from .clients import subscribe

    return subscribe(*args, **kwargs)


def _activity(name):
    from .clients import activity

    return activity(name)


def register_system(pool):
    from ..capabilities import ui_core

    pool["session.implementation.register"](_register)
    pool["model.implementation.register"](_register_model_context)
    pool["permission.implementation.register"](ui_core.publish_interaction)


def _register_model_context(services):
    from ..capabilities import tool_core, ui_core

    tool_core.publish_model(services)
    ui_core.publish_model(services)


def _register(services):
    from .api import register
    from ..capabilities import tool_core, ui_core
    from ..capabilities.background_session import background_session

    register(services)
    services.provide("open_client", _open_client)
    services.provide("observe_members", _observe)
    services.provide("set_preference", _update_setting)
    services.provide("session_command", _command)
    services.provide("session_state", _state)
    services.provide("session_subscribe", _subscribe)
    services.provide("activity", _activity)
    tool_core.publish(services)
    ui_core.publish(services)
    services.provide("ui_session_library", _session_library)
    services.provide("ui_session_command", _session_command)
    services.provide("ui_session_state", _session_state)
    services.provide("ui_session_events", _session_events)
    services.provide("ui_session_background", background_session)


def _session_command(host, ctx):
    from ..capabilities.session import session_command

    return session_command(host, ctx)


def _session_events(host, ctx):
    from ..capabilities.session import session_events

    return session_events(host, ctx)


def _session_library(host, ctx):
    from ..capabilities.session import session_library

    return session_library(host, ctx)


def _session_state(host, ctx):
    from ..capabilities.session import session_state

    return session_state(host, ctx)
