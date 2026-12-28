"""通过公开能力池接口，测一次服务替换经多个可选分支汇合的开销。"""

import logging
from contextlib import ExitStack
from pathlib import Path
from statistics import median, quantiles
from time import perf_counter

from drifox_zero import configure

configure(Path(__file__).resolve().parents[1])

from drifox_zero.capabilities.registry import CapabilityRegistry


def measure(width, rounds=25):
    registry = CapabilityRegistry()
    source = "service.origin:read"
    outputs = [f"service.worker-{i}:run" for i in range(width)]
    observed = []

    def pool(name, *ids):
        return registry.build_pool(plugin=name, host=None, surface="tool", declared=ids)

    try:
        for i, cid in enumerate(outputs):
            worker = pool(f"worker-{i}", source, cid)
            worker.inject(source, lambda ready, key=cid: ready.provide(key, ready[source]))
        data = pool("origin", source)
        group = data.provide_many({source: lambda: 0})
        client = pool("client", *outputs)
        client.inject([], lambda ready: observed.append(len(ready)), optional=outputs)
        times = []
        for revision in range(1, rounds + 1):
            observed.clear()
            begin = perf_counter()
            group.replace({source: lambda n=revision: n})
            times.append((perf_counter() - begin) * 1000)
            assert observed[-1] == width and all(client[cid]() == revision for cid in outputs)
        print(
            f"width={width} setups={len(observed)} p50_ms={median(times):.3f} "
            f"p95_ms={quantiles(times, n=100, method='inclusive')[94]:.3f}"
        )
    finally:
        registry.clear()


def measure_commit(width=1024, rounds=25):
    """单独测已受清单上限约束的服务组提交，不计组装和退出清理。"""
    registry = CapabilityRegistry()
    actions = {f"service.pack:read{i}": lambda: 1 for i in range(width)}
    times = []
    try:
        for _ in range(rounds):
            with ExitStack() as cleanup, registry.stage_reload("pack", cleanup, surface="tool") as publish:
                candidate = registry.build_pool(surface="tool", plugin="pack", host=None, declared=actions.keys())
                candidate.provide_many(actions)
                candidate._scope.restrict(frozenset(actions))
                start = perf_counter()
                with publish():
                    pass
                times.append(1000 * (perf_counter() - start))
            assert set(registry.registered()) == actions.keys()
        print(f"commit={width} p50_ms={median(times):.3f} p95_ms={quantiles(times, n=100, method='inclusive')[94]:.3f}")
    finally:
        registry.clear()


if __name__ == "__main__":
    logging.getLogger("drifox_zero.capabilities.pool").setLevel(logging.ERROR)
    for count in (8, 32, 128):
        measure(count)
    measure_commit()
