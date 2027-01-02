"""桌面插件生命周期和版本化刷新事件。"""

from . import _manager
from .api import _host_service


def steps(ready=None):
    return _host_service().desktop_steps(ready)


def reload_idle_ms():
    return _host_service().reload_idle_ms()


def prepare_indexes():
    from ..dependencies import base_resources

    if _manager().is_initialized():
        base_resources.get_local_skills()


def stop():
    _host_service().stop()


def subscribe_changes_v1(callback):
    channel = _host_service().desktop_changes_v1
    token = channel.connect(callback)

    def release():
        channel.disconnect(token)

    return release


def change_event_v1(result, name, sequence):
    """Only invalidation flags reach desktop clients. Preserve the sequence for cross-window deduplication."""
    flags = ("agent_runtimes", "ui", "commands", "themes", "skills", "mcp", "providers")
    event = {key: bool(result[key]) for key in flags if key in result}
    agents = result.get("agents", 0)
    event.update(version=1, _event_seq=sequence, _plugin_name=name)
    event["agents"] = agents if type(agents) is int else int(bool(agents))
    return event


def reload_status_v1(name):
    from .desktop_plugins import reload_outcome

    state, detail = reload_outcome(name)
    return {"version": 1, "state": state, "detail": detail}
