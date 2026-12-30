"""分发入口只负责启动和停止执行进程。"""

from contextlib import contextmanager


def _worker(sock):
    from drifox_zero.process_pool import ProcessPool
    from ..dependencies import dispatch, plugin_host

    node = ProcessPool(sock, post=dispatch.post, worker=True)
    host = plugin_host()
    try:
        node.join(host.start_runtime)
        dispatch.wait_for(node.stopped.is_set)
    finally:
        node.close()
        host.stop()


def _entries(pool):
    pool["interaction.entry.register"]("backend", _worker)


@contextmanager
def _desktop():
    from drifox_zero.process_pool import start_process
    from ..dependencies import dispatch

    hub = start_process(entry="main.py", flag="--backend-worker", post=dispatch.post)
    try:
        yield
    finally:
        hub.close()


def _serve(**options):
    from ..serve import run

    return run(**options)


def register_system(services):
    if services.surface == "runtime":
        services.provide("register_entries", _entries)
        services.provide("desktop", _desktop)
        services.provide("serve", _serve)
