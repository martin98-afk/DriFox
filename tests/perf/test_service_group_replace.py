"""测量同一组服务热切换，按实际受影响的功能数核对重绑次数。"""

from statistics import median, quantiles
from time import perf_counter_ns

import pytest

from drifox_zero.capabilities.registry import CapabilityRegistry


@pytest.mark.perf
@pytest.mark.parametrize("changed", [0, 1, 4])
def test_service_group_replace(changed):
    reg = CapabilityRegistry()
    ids = tuple(f"service.store:item{i}" for i in range(4))
    calls, times = [], []
    try:
        initial = dict.fromkeys(ids, lambda: 0)
        source = reg.build_pool(plugin="store", surface="tool", declared=ids, host=None)
        group = source.provide_many(initial)
        for i in range(128):
            cid = ids[i % len(ids)]
            pool = reg.build_pool(plugin=f"p-{i}", surface="tool", declared=ids, host=None)
            pool.inject(cid, lambda ready, key=cid: calls.append(ready[key]()))
        for version in range(1, 56):
            actions = initial | dict.fromkeys(ids[:changed], lambda v=version: v)
            calls.clear()
            begin = perf_counter_ns()
            group.replace(actions)
            times.append((perf_counter_ns() - begin) / 1e6)
            assert calls == [version] * (32 * changed)
        times = times[5:]
        p95 = quantiles(times, n=100, method="inclusive")[94]
        print(f"changed={changed} setups={len(calls)} p50_ms={median(times):.4f} p95_ms={p95:.4f}")
    finally:
        reg.clear()
    assert not reg._effects and not reg.registered()
