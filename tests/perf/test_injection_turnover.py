"""相同的操作、作用域数量与重绑定次数，分开测量注入和资源回收的成本。"""

from statistics import median, quantiles
from time import perf_counter_ns

import pytest

from drifox_zero.capabilities.registry import CapabilityRegistry


@pytest.mark.perf
@pytest.mark.parametrize("cleanup", [False, True])
def test_injection_turnover(cleanup):
    registry = CapabilityRegistry()
    pool = registry.build_pool(plugin="dashboard", host=None, declared={"session.read"}, surface="tool")
    starts, stops = [], []

    def setup(ready):
        version = ready["session.read"]
        starts.append(version)
        if cleanup:
            return lambda: stops.append(version)

    for _ in range(512):
        pool.inject("session.read", setup)
    samples = []
    try:
        for version in range(61):
            starts.clear()
            stops.clear()
            begin = perf_counter_ns()
            registry.register("session.read", lambda _, *, v=version: v, surface="tool")
            samples.append((perf_counter_ns() - begin) / 1e6)
            assert starts == [version] * 512
            assert stops == ([version - 1] * 512 if cleanup and version else [])
        samples = samples[11:]
        p95 = quantiles(samples, n=100, method="inclusive")[94]
        print(f"turnover cleanup={cleanup} p50_ms={median(samples):.3f} p95_ms={p95:.3f}")
    finally:
        registry.clear()
    assert not registry._effects
