"""只登记服务。入口发现和 CLI 帮助均不创建进程。"""


def _worker(*args):
    from ..server import run

    return run(*args)


def _entries(pool):
    pool["interaction.entry.register"]("backend", _worker)


def _connect():
    from ..client import connect

    return connect()


def _activity(name):
    from ..client import activity

    return activity(name)


def _serve(**options):
    from ..serve import run

    return run(**options)


def register_system(services):
    if services.surface == "runtime":
        services.provide("register_entries", _entries)
        services.provide("connect", _connect)
        services.provide("activity", _activity)
        services.provide("serve", _serve)
