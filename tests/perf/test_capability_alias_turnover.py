"""保留大量独立清单，测量替换单个兼容键时的写入和重新取值开销。"""

from statistics import median, quantiles
from time import perf_counter_ns

import pytest

from drifox_zero.capabilities.registry import CapabilityRegistry


@pytest.mark.perf
def test_alias_turnover():
    reg = CapabilityRegistry()
    reg.register("session.read", lambda _: "primary", surface="tool")
    reg.register("session.write", lambda _: "other", surface="tool")
    readers = [
        reg.build_pool(
            plugin=f"reader-{i}", host=None, surface="tool", declared={"session.write", f"service.peer-{i}:read"}
        )
        for i in range(2048)
    ]
    user = reg.build_pool(plugin="active", host=None, surface="tool", declared={"session.read"})
    samples = []
    try:
        for i in range(31):
            start = perf_counter_ns()
            reg.register("session.read", lambda _, *, v=i: v, surface="tool", legacy_key="read")
            assert user.legacy("read", "session.read") == i
            samples.append((perf_counter_ns() - start) / 1e6)
            # 保证下一轮仍有同样多的活跃池，不把消费者的访问时间算进提交。
            assert all("session.write" in reader for reader in readers)
        p95 = quantiles(samples[1:], n=100, method="inclusive")[94]
        print(f"alias 1/2049 p50_ms={median(samples[1:]):.4f} p95_ms={p95:.4f}")
    finally:
        reg.clear()


@pytest.mark.perf
def test_alias_removal_with_unrelated_keys():
    reg = CapabilityRegistry()
    reg.register("session.write", lambda _: "other", surface="tool")
    for n in range(2048):
        reg.register("session.write", lambda _: "key", surface="tool", legacy_key=f"other-{n}")
    user = reg.build_pool(plugin="active", host=None, surface="tool", declared={"session.read"})
    samples = []
    try:
        for i in range(51):
            start = perf_counter_ns()
            reg.register("session.read", lambda _: "primary", surface="tool")
            reg.register("session.read", lambda _, *, v=i: v, surface="tool", legacy_key="read")
            assert user.legacy("read", "session.read") == i
            reg.unregister("session.read", surface="tool")
            assert "session.read" not in user
            samples.append((perf_counter_ns() - start) / 1e6)
        p95 = quantiles(samples[1:], n=100, method="inclusive")[94]
        print(f"alias cycle 1/2049 p50_ms={median(samples[1:]):.4f} p95_ms={p95:.4f}")
    finally:
        reg.clear()
