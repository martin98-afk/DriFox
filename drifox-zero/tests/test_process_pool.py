"""通过真实双向通道验证一个与上层应用无关的服务。"""

import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from types import SimpleNamespace

import pytest

from drifox_zero.capabilities.registry import CapabilityRegistry
from drifox_zero.distribution import primary_surface
from drifox_zero.process_pool import ProcessPool

READ = "service.measure:read"
RENDER = "service.canvas:render"
TARGET = "service.measure:widget"
SIDE = primary_surface()


@pytest.fixture
def pair():
    left, right = socket.socketpair()
    with ThreadPoolExecutor(1) as loop:
        host = ProcessPool(left, registry=CapabilityRegistry(), post=loop.submit)
        worker = ProcessPool(right, worker=True, registry=CapabilityRegistry(), post=loop.submit)
        spec = [
            (READ, SIDE, "worker", None),
            (RENDER, SIDE, "host", None),
            (TARGET, SIDE, "worker", {"methods": ["public"]}),
        ]
        grants = {"viewer": {READ, TARGET}, "measure": {RENDER}}
        with patch.object(CapabilityRegistry, "resolve_declared", lambda _, owner: grants.get(owner, set())):
            for node in (host, worker):
                node.install(spec, {})
                node.ready = True
                node.channel.start()
            try:
                yield host, worker
            finally:
                host.close()
                worker.close()


def wait_for(predicate):
    deadline = time.monotonic() + 3
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(0.005)


def consumer(node, owner="viewer"):
    return node.registry.build_pool(host=None, plugin=owner, surface=SIDE)


def test_nested_calls_and_data(pair):
    host, worker = pair
    host.registry.register(RENDER, lambda _: lambda n: n * 2, surface=SIDE, owner="canvas")

    def provider(host, ctx):
        render = consumer(worker, "measure")[RENDER]

        def read(n, callback):
            return {"$zero": "ref", 1: callback(render(n)), "again": lambda: ctx.plugin}

        return read

    worker.registry.register(READ, provider, surface=SIDE, owner="measure")
    wait_for(lambda: READ in consumer(host) and RENDER in consumer(worker, "measure"))
    data = consumer(host)[READ](3, lambda n: n + 1)
    assert data[1] == 7 and data["$zero"] == "ref"
    assert data["again"]() == "viewer"
    with pytest.raises(PermissionError):
        consumer(host, "other")[READ]
    with pytest.raises(PermissionError):
        host.channel.call("bind", owner="other", cid=READ, surface=SIDE, context=None, lease="other")
    with pytest.raises(PermissionError):
        host.channel.call("bind", owner="viewer", cid=RENDER, surface=SIDE, context=None, lease="wrong")


def test_branch_cleanup_and_interface(pair):
    host, worker = pair
    closed = threading.Event()
    item = SimpleNamespace(public=lambda: 3, private=lambda: 4)

    def provide(host, ctx):
        ctx.scope.on_dispose(closed.set)
        return lambda: item

    worker.registry.register(TARGET, provide, surface=SIDE, owner="measure")
    wait_for(lambda: TARGET in consumer(host))
    branch = consumer(host).branch(TARGET)
    widget = branch[TARGET]()
    assert widget.public() == 3 and widget is branch[TARGET]()
    with pytest.raises(AttributeError):
        widget.private()
    with pytest.raises(PermissionError):
        widget._invoke("private")
    branch.close()
    assert closed.wait(2)
    wait_for(lambda: not worker.refs.identities)
    with pytest.raises(PermissionError):
        widget.public()


def test_replacement_and_disconnect(pair):
    host, worker = pair

    def publish(n):
        old = host.registry._entries.get((READ, SIDE))
        worker.registry.register(READ, lambda _: lambda: n, surface=SIDE, owner="measure")
        wait_for(lambda: host.registry._entries.get((READ, SIDE)) is not old)

    publish(1)
    pool = consumer(host)
    old = pool[READ]
    assert old() == 1
    publish(2)
    with pytest.raises(PermissionError):
        old()
    assert pool[READ]() == 2
    worker.close()
    assert host.stopped.wait(2)
    assert host.channel.closed.is_set()


def test_worker_can_bind_host_during_startup(pair):
    host, worker = pair
    host.registry.register(RENDER, lambda _: lambda n: n * 2, surface=SIDE, owner="canvas")
    wait_for(lambda: RENDER in consumer(worker, "measure"))
    worker.ready = False
    seen = []
    worker._startup = lambda: seen.append(consumer(worker, "measure")[RENDER](4))
    assert host.channel.call("start") == []
    assert seen == [8] and worker.ready
    with pytest.raises(ValueError):
        host.channel.call("start")


def test_submit_preserves_order_without_waiting_for_service(pair):
    from drifox_zero.application import submit

    host, worker = pair
    started, release = threading.Event(), threading.Event()
    calls, results = [], []

    def read(n):
        calls.append(n)
        if n == 1:
            started.set()
            assert release.wait(3)
        return n

    worker.registry.register(READ, lambda _: read, surface=SIDE, owner="measure")
    wait_for(lambda: READ in consumer(host))
    operation = consumer(host)[READ]
    try:
        submit(operation, results.append, 1)
        assert started.wait(2)
        submit(operation, results.append, 2)
        assert not results
    finally:
        release.set()
    wait_for(lambda: len(results) == 2)
    assert calls == [1, 2]
    assert [reply.result() for reply in results] == calls
    stats = host.channel.metrics()
    assert stats["async_calls"] == 2
    assert stats["bytes"] > 0 and stats["frames"] >= 3


def test_disconnect_rejects_pending_submit_once(pair):
    from drifox_zero.application import submit

    host, worker = pair
    started, release = threading.Event(), threading.Event()
    results = []

    def read():
        started.set()
        release.wait(3)

    worker.registry.register(READ, lambda _: read, surface=SIDE, owner="measure")
    wait_for(lambda: READ in consumer(host))
    try:
        submit(consumer(host)[READ], results.append)
        assert started.wait(2)
        host.channel.close()
    finally:
        release.set()
    wait_for(lambda: bool(results))
    assert len(results) == 1
    with pytest.raises(ConnectionError):
        results[0].result()
