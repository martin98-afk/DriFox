"""保持目标授权与分支数不变，测量无关插件数量对定向撤权和诊断的影响。"""

from statistics import median
from time import perf_counter_ns

import pytest

from drifox_zero.capabilities import registry
from drifox_zero.capabilities.registry import CapabilityRegistry


@pytest.mark.perf
@pytest.mark.parametrize("peers", [0, 4096])
def test_one_scope_among_unrelated_branches(peers, monkeypatch):
    manifests = {f"p-{i}": {} for i in range(peers)}
    monkeypatch.setattr(registry, "bundled", lambda: manifests)
    reg = CapabilityRegistry()
    monkeypatch.setattr(reg, "resolve_declared", lambda _: frozenset({"session.read"}))
    reg.register("session.read", lambda _: "alive", surface="tool")
    target = reg.build_pool(plugin="active", surface="tool", host=object())
    try:
        for i in range(peers):
            reg.build_pool(plugin=f"p-{i}", surface="tool", host=object()).branch("session.read")
        for action in (reg.invalidate_declared, reg.dependency_snapshot, reg.runtime_snapshot):
            samples = []
            for _ in range(110):
                start = perf_counter_ns()
                action("active")
                samples.append((perf_counter_ns() - start) / 1e6)
            samples = samples[10:]
            print(f"{action.__name__} peers={peers} p50_ms={median(samples):.4f} p95_ms={sorted(samples)[94]:.4f}")
        assert target["session.read"] == "alive"
        assert len(reg.runtime_snapshot("active")["scopes"]) == 1
        assert len(reg.runtime_snapshot()["scopes"]) == 2 * peers + 1
    finally:
        reg.clear()
