"""执行器、团队和工具管理能力。"""


def _workspace(*args, **kwargs):
    from ..execution.workspace import invoke

    return invoke(*args, **kwargs)


def register_system(services):
    if services.surface == "runtime":
        services.provide("workspace", _workspace)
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
