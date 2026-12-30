"""执行器、团队和工具管理能力。"""


def _workspace(*args, **kwargs):
    from ..execution.workspace import invoke

    return invoke(*args, **kwargs)


def _child_session(scope_id):
    from ..execution.children import child_session

    return child_session(scope_id)


def register_system(pool):
    pool["tool.implementation.register"](_register)


def _register(services):
    from .api import register
    from ..capabilities import mcp_core, ui_core, tool_core

    register(services)
    services.provide("workspace", _workspace)
    services.provide("child_session", _child_session)
    mcp_core.publish(services)
    ui_core.publish(services)
    tool_core.publish(services)
