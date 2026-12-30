"""只登记服务。入口发现和 CLI 帮助均不创建进程。"""


def _worker(*args):
    from ..server import run

    return run(*args)


def _entries(pool):
    pool["interaction.entry.register"]("backend", _worker)


def _desktop(handler):
    from .. import ports

    ports.role = "frontend"
    return ports.frontend.bind(handler)


def _session_route(name, host, ctx):
    from .. import ports

    if ports.role != "frontend":
        return None
    from ..routes import remote

    return remote(_connect(), name, host, ctx)


def _connect():
    from ..client import connect

    return connect()


def _teams():
    from ..client import TeamClient

    return TeamClient()


def _activity(name):
    from ..client import activity

    return activity(name)


def _serve(**options):
    from ..serve import run

    return run(**options)


def _remote(operation):
    def bind(host):
        from ..ports import frontend

        scope = getattr(getattr(host, "_backend", None), "_window_id", "")
        def invoke(**request):
            if not scope or frontend.side != "backend":
                raise RuntimeError("未连接桌面前端")
            return frontend.call(operation, scope, request)

        return invoke

    return bind


def register_system(services):
    if services.surface == "tool":
        services.register("service.backend_host:live_preview", _remote("preview"))
        services.register("service.backend_host:live_rebuild", _remote("rebuild"))

    if services.surface == "runtime":
        services.provide("register_entries", _entries)
        from .. import ports

        services.provide("side", lambda: ports.role)
        services.provide("session_route", _session_route)
        services.provide("desktop", _desktop)
        services.provide("subagents", lambda: ports.subagents)
        services.provide("connect", _connect)
        services.provide("teams", _teams)
        services.provide("activity", _activity)
        services.provide("serve", _serve)
