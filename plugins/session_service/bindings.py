"""绑定本管理插件声明的下游契约。"""

from functools import cache

from drifox_zero.application import link, operations

operation, factory = operations()


_remote = link("service.backend_host:session_route")


@cache
def route(name, role):
    local = factory(role)

    def bind(host, ctx):
        remote = _remote(name, host, ctx)
        return remote if remote is not None else local(host, ctx)

    return bind
