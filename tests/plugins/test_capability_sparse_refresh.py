"""局部更新应精确到入口和授权集合，包括淘汰后仍由插件持有的旧池。"""

import pytest

from drifox_zero.capabilities.pool import CapabilityDenied
from drifox_zero.capabilities.registry import CapabilityRegistry


@pytest.fixture
def reg():
    registry = CapabilityRegistry()
    yield registry
    registry.clear()


def test_sparse_replacement_does_not_enumerate_other_specs(reg, monkeypatch):
    reg.register("session.read", lambda _: "initial", surface="tool")
    legacy = reg.build_pool(plugin="v1", surface="tool", host=None, declared=None)
    other = reg.build_pool(plugin="ui", surface="ui", host=None, declared={"session.read"})
    readers = [reg.build_pool(plugin=f"p-{i}", surface="tool", host=None, declared={"session.read"}) for i in range(3)]
    assert [pool["session.read"] for pool in readers] == ["initial"] * 3

    with monkeypatch.context() as patch:
        patch.setattr(reg._live_specs, "items", lambda: pytest.fail("局部更新不应全表扫描"))
        reg.register("session.read", lambda _: "current", surface="tool")
        assert legacy["session.read"] == "current" and "session.read" not in other
        assert readers[0]["session.read"] == "current"
        reg.unregister("session.read", surface="tool")
        assert all("session.read" not in view for view in readers)
        reg.register("session.read", lambda _: "back", surface="tool")
        assert [view["session.read"] for view in readers] == ["back"] * 3
        assert reg.build_pool(plugin="ui", surface="ui", host=None, declared={"session.read"}) is other


def test_overflow_retires_one_cache_entry_and_keeps_revocation(reg, monkeypatch):
    monkeypatch.setattr("drifox_zero.capabilities.registry._CACHE_MAX", 4)
    reg.register("process.start", lambda _: lambda: "old")

    def get(i):
        return reg.build_pool(plugin=f"p-{i}", surface="ui", host=None, declared={"process.start", f"service.x:v{i}"})

    oldest, second, third, fourth = (get(i) for i in range(4))
    saved = oldest["process.start"]
    get(4)
    assert get(1) is second and get(2) is third and get(3) is fourth
    reg.release_plugin("p-2")
    assert third.status("process.start") == "disposed"
    reg.register("process.start", lambda _: lambda: "new")
    with pytest.raises(CapabilityDenied, match="提供者已更换"):
        saved()
    assert oldest["process.start"]() == second["process.start"]() == "new"


def test_retired_readers_do_not_participate_in_later_changes(reg):
    views = [
        reg.build_pool(plugin=f"p-{i}", surface="tool", host=None, declared={"agent.read", f"service.p-{i}:run"})
        for i in range(80)
    ]
    reg.register("agent.read", lambda _: 1, surface="tool")
    assert views[0]["agent.read"] == 1
    # 其余 79 个插件只持有旧代，不应继续占用两类订阅位置。
    assert len(reg._service_users["tool", "agent.read"]) == 1
    assert ("tool", "service.p-1:run") not in reg._service_users
    reg.register("agent.read", lambda _: 2, surface="tool")
    assert all(pool["agent.read"] == 2 for pool in views)


def test_clear_closes_all_grants_before_cleanup_and_prevents_reentry(reg):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import ExitStack

    cid = "session.read"
    reg.register(cid, lambda _: lambda: "old", surface="tool")

    def pool(name):
        return reg.build_pool(plugin=name, host=None, surface="tool", declared={cid})

    first, second = pool("first"), pool("second")
    read_first, read_second = first[cid], second[cid]
    calls = []

    def retire(other):
        # 清理期间不能借同名或其它名字重建订阅，也不能在持有注册表锁时执行清理。
        reg.clear()
        with pytest.raises(CapabilityDenied):
            other()
        with ThreadPoolExecutor(1) as worker, pytest.raises(RuntimeError, match="清空"):
            worker.submit(pool, "reopened").result(timeout=2)
        with ExitStack() as stack, pytest.raises(RuntimeError, match="清空"):
            with reg.stage_reload("first", stack, surface="tool"):
                pytest.fail("不应重新进入试载")
        calls.append("stopped")

    first.on_dispose(lambda: retire(read_second))
    second.on_dispose(lambda: retire(read_first))
    reg.clear()
    assert calls == ["stopped", "stopped"]
    assert not reg._scopes and not reg._effects
    reg.register(cid, lambda _: lambda: "new", surface="tool")
    assert pool("first")[cid]() == "new"
    with pytest.raises(CapabilityDenied):
        read_first()
