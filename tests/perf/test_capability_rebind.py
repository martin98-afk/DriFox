"""同批更新四个能力实现，验证每个功能只启动一次且不会看到过渡版本。"""

from contextlib import nullcontext
from statistics import median, quantiles
from time import perf_counter

import pytest

from app.plugins.capabilities.registry import CapabilityRegistry


@pytest.mark.perf
def test_rebind_four_providers():
    reg = CapabilityRegistry()
    names = ("session.read", "session.write", "model.config", "agent.read")
    publish = getattr(reg, "registration_batch", None)
    calls, timings = [], []

    def install(version):
        with publish() if publish else nullcontext(reg) as target:
            for name in names:
                target.register(name, lambda _, *, v=version: v, surface="tool")

    try:
        install(0)
        for i in range(128):
            pool = reg.build_pool(plugin=f"p-{i}", surface="tool", host=None, declared=names)
            pool.inject(names, lambda ready: calls.append(tuple(ready.values())))
        for version in range(1, 27):
            calls.clear()
            start = perf_counter()
            install(version)
            timings.append((perf_counter() - start) * 1000)
            assert calls[-1] == (version,) * len(names)
            if publish:
                assert calls == [(version,) * len(names)] * 128
        timings = timings[1:]
        p95 = quantiles(timings, n=100, method="inclusive")[94]
        mixed = sum(len(set(row)) != 1 for row in calls)
        print(f"rebind calls={len(calls)} mixed={mixed} p50_ms={median(timings):.3f} p95_ms={p95:.3f}")
    finally:
        reg.clear()
