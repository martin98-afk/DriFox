"""执行器、团队和工具管理能力。"""


def _workspace(*args, **kwargs):
    from ..execution.workspace import invoke

    return invoke(*args, **kwargs)


def _child_session(scope_id):
    from ..execution.children import child_session

    return child_session(scope_id)


def register_system(services):
    if services.surface == "runtime":
        services.provide("workspace", _workspace)
        services.provide("child_session", _child_session)
        from .api import register as register_api

        register_api(services)
        return

    if services.surface == "ui":
        from ..capabilities import mcp_core
        from ..capabilities.ui_core import register

        mcp_core.register(services)
    elif services.surface == "tool":
        from ..capabilities.tool_core import register
    else:
        return

    register(services)
