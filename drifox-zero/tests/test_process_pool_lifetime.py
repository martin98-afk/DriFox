"""绑定与消费作用域、通道关闭交错时，双方都必须撤销租约。"""

import socket

import pytest

from drifox_zero.capabilities.registry import CapabilityRegistry
from drifox_zero.capabilities.scope import PluginScope
from drifox_zero.distribution import primary_surface
from drifox_zero.process_pool import ProcessPool

READ = "service.measure:read"
SIDE = primary_surface()


@pytest.fixture
def pair(monkeypatch):
    left, right = socket.socketpair()

    def post(callback):
        callback()

    host = ProcessPool(left, registry=CapabilityRegistry(), post=post)
    worker = ProcessPool(right, worker=True, registry=CapabilityRegistry(), post=post)
    monkeypatch.setattr(CapabilityRegistry, "resolve_declared", lambda _, owner: {READ} if owner == "viewer" else set())
    worker.install([(READ, SIDE, "worker", None)], {})
    host.channel.start()
    worker.channel.start()
    try:
        yield host, worker
    finally:
        host.close()
        worker.close()


def test_consumer_closed_just_before_bind_retires_remote_lease(pair, monkeypatch):
    host, worker = pair
    scope = PluginScope("viewer", SIDE)
    released = []

    def provider(host, ctx):
        ctx.scope.on_dispose(lambda: released.append(True))
        return lambda: 1

    def check():
        if scope.closed:
            raise PermissionError("closed")

    call = host.channel.call

    def close_and_send(*args, **kwargs):
        scope.close()
        return call(*args, **kwargs)

    worker.registry.register(READ, provider, surface=SIDE, owner="measure")
    monkeypatch.setattr(host.channel, "call", close_and_send)
    with pytest.raises(PermissionError, match="closed"):
        host.bind("viewer", SIDE, READ, None, scope, check)
    call("retire", lease="barrier")
    assert released == [True]
    assert not worker.leases and not worker.refs.entries


def test_disconnect_during_export_does_not_resurrect_a_lease(pair):
    _, worker = pair
    released = []

    def provider(host, ctx):
        ctx.scope.on_dispose(lambda: released.append(True))
        worker.close()
        return lambda: 1

    worker.registry.register(READ, provider, surface=SIDE, owner="measure")
    with pytest.raises(ConnectionError):
        worker.receive("bind", owner="viewer", surface=SIDE, cid=READ, context=None, lease="closing")
    assert released == [True]
    assert not worker.leases and not worker.refs.entries


def test_shutdown_during_start_does_not_restore_ready(pair):
    _, worker = pair
    worker._startup = worker.close
    worker.receive("start")
    assert worker.stopped.is_set() and not worker.ready


def test_disconnect_releases_unused_startup_callback(pair):
    _, worker = pair
    worker._startup = lambda: None
    worker.close()
    assert worker._startup is None
