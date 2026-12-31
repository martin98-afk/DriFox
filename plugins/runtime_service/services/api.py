"""按需公开契约成员，保留实例和注册表的所有权。"""


def register(services):
    publish_module = services.local_interfaces(register)
    from .observations import observations

    services.provide("begin_observation", observations.begin)
    publish_module(
        "agent_runtime",
        "..contracts.agent_runtime",
        "AgentRuntime",
        "RuntimeServices",
        "RuntimeSession",
        "SessionRuntimeProvider",
    )
    publish_module(
        "agent_runtimes",
        "..registries.agent_runtime_registry",
        "runtime_options",
        "selection",
        "selectable",
        "normalize_id",
        "session_choice",
        "set_session_choice",
        "inherit",
        "team_choice",
    )
    publish_module("runtime_registry", "..registries.agent_runtime_registry", "AgentRuntimeRegistry")
    publish_module("agent_runtime_registry_api", "..registries.agent_runtime_registry", "resolve_runtime")
    publish_module("agent_runtime_api", "..contracts.agent_runtime", "RuntimeServices")
