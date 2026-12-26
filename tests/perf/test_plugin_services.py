"""精确服务变更经过能力池、依赖注入和清理。无关签名和订阅在计时期间保持存活。"""

import gc
from statistics import median, quantiles
from time import perf_counter_ns
from weakref import WeakSet

import pytest

from app.plugins.capabilities.registry import CapabilityRegistry


@pytest.mark.perf
@pytest.mark.parametrize("peers, consumers", [(0, 1), (1024, 1), (1024, 128)])
def test_service_restart_cost(peers, consumers):
    reg = CapabilityRegistry()
    cid = "service.backend:read"

    def pool(name, key):
        return reg.build_pool(plugin=name, host=None, surface="tool", declared={key})

    def start(ready):
        version = ready[cid]()
        seen.append(version)
        return lambda: seen.append(-version)

    data = pool("backend", cid)
    seen, timings = [], []
    try:
        # 未就绪的服务也有等待中的依赖，不能只测多个用户共享同一份声明的情况。
        for i in range(peers):
            key = f"service.peer-{i}:read"
            pool(f"reader-{i}", key).inject(key, lambda _: pytest.fail("unrelated service"))
        for i in range(consumers):
            pool(f"active-{i}", cid).inject(cid, start)
        for version in range(1, 122):
            seen.clear()
            begin = perf_counter_ns()
            remove = data.provide(cid, lambda version=version: version)
            remove()
            timings.append((perf_counter_ns() - begin) / 1e6)
            assert seen == [version] * consumers + [-version] * consumers
        samples = timings[-100:]
        p95 = quantiles(samples, n=100, method="inclusive")[94]
        print(f"service peers={peers} consumers={consumers} p50_ms={median(samples):.4f} p95_ms={p95:.4f}")
    finally:
        reg.clear()
    assert not reg._effects and not reg.registered()


@pytest.mark.stress
def test_service_lifecycle_releases_old_generations():
    """持续保留原始池、订阅和最后一份旧句柄，不能让它们留住旧实现或每轮清理动作。"""
    from app.plugins.capabilities.pool import CapabilityDenied

    reg = CapabilityRegistry()
    source, output = "service.database:revision", "service.project:revision"

    def pool(plugin, *ids):
        return reg.build_pool(surface="tool", host=None, plugin=plugin, declared=ids)

    data = pool("database", source)
    transform = pool("project", source, output)
    consumer = pool("view", output)
    implementations = WeakSet()
    seen = retired = 0

    def operation(value):
        def read():
            return value

        implementations.add(read)
        return read

    def render(ready):
        ready.provide(output, operation(ready[source]() + 1))

    def stop():
        nonlocal retired
        retired += 1

    def display(ready):
        nonlocal seen
        assert ready[output]() == seen + 1
        seen += 1
        return stop

    try:
        renderer = transform.inject(source, render)
        viewer = consumer.inject(output, display)
        for i in range(10_000):
            remove = data.provide(source, operation(i))
            saved = consumer[output]
            assert saved() == i + 1
            remove()
            if (i + 1) % 1000:
                continue
            with pytest.raises(CapabilityDenied):
                saved()
            gc.collect()
            assert not implementations and not reg.registered()
            assert seen == retired == i + 1
            assert sum(len(scope._callbacks) for scope in reg._scopes.values()) == 2
            assert not any(scope.service_keys for scope in reg._scopes.values())
            assert renderer.snapshot()["status"] == viewer.snapshot()["status"] == "waiting"
    finally:
        reg.clear()
    assert reg.dependency_snapshot() == {"services": [], "bindings": []}
    assert not reg._effects and not reg._scopes
