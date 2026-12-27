"""会话和模型能力的发布者。每一条请求均使用调用插件自己的 PoolContext。"""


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


def _session_reader(pool, session_id: str, *fields: str):
    """只传递一次绑定的会话读取操作。拒绝后端切换到其它会话和暴露 extras 加载器。"""
    if not isinstance(session_id, str) or not session_id.strip():
        raise ValueError("需要有效的会话 ID")
    if not fields or set(fields) - {"session_id", "name", "messages", "system_prompt"}:
        raise ValueError("需要指定允许读取的会话字段")
    read = pool.restrict("session.read")["session.read"]
    sid = session_id.strip()

    def snapshot():
        from copy import deepcopy

        data = read(session_id=sid)
        if data.get("session_id") != sid:
            raise LookupError("目标会话已失效")
        return {key: deepcopy(data[key]) for key in fields if key in data}

    return snapshot


def register_system(services):
    if services.surface == "runtime":
        services.provide("session_reader", _session_reader)
        from .api import register as register_api

        register_api(services)
        services.provide("session_command", _command)
        services.provide("session_state", _state)
        services.provide("session_subscribe", _subscribe)
        services.provide("activity", _activity)
        return

    if services.surface == "ui":
        from ..capabilities.background_session import background_session
        from ..capabilities.session import session_command, session_events, session_library, session_state
        from ..capabilities.ui_core import register

        services.register("session.library", session_library)
        services.register("session.command", session_command)
        services.register("session.state", session_state)
        services.register("session.events", session_events)
        services.register("session.background", background_session)
    elif services.surface == "tool":
        from ..capabilities.tool_core import register
    else:
        return

    register(services)
