"""按需公开契约成员，保留实例和注册表的所有权。"""

from drifox_zero.application import exports


def _agent_runtime():
    from ..contracts import agent_runtime

    return exports(agent_runtime, "AgentRuntime", "RuntimeServices", "RuntimeSession", "SessionRuntimeProvider")


def _agent_runtimes():
    from ..registries import agent_runtime_registry

    return exports(
        agent_runtime_registry,
        "runtime_options",
        "selection",
        "selectable",
        "normalize_id",
        "session_choice",
        "set_session_choice",
        "inherit",
        "team_choice",
    )


def _runtime_registry():
    from ..registries import agent_runtime_registry

    return exports(agent_runtime_registry, "AgentRuntimeRegistry")


def _agent_runtime_registry_api():
    from ..registries import agent_runtime_registry

    return exports(agent_runtime_registry, "resolve_runtime")


def _agent_runtime_api():
    from ..contracts import agent_runtime

    return exports(agent_runtime, "RuntimeServices")


def register(services):
    from .observations import observations

    services.provide("begin_observation", observations.begin)
    services.interface("agent_runtime", _agent_runtime)
    services.interface("agent_runtimes", _agent_runtimes)
    services.interface("runtime_registry", _runtime_registry)
    services.interface("agent_runtime_registry_api", _agent_runtime_registry_api)
    services.interface("agent_runtime_api", _agent_runtime_api)
