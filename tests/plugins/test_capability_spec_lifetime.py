"""不同插件可以共用规格。授权、已构造实例和资源清理始终独立。"""

import gc
from weakref import ref

import pytest

from drifox_zero.capabilities.pool import CapabilityDenied
from drifox_zero.capabilities.registry import CapabilityRegistry


def test_identical_declarations_share_only_the_provider_index(monkeypatch):
    reg = CapabilityRegistry()
    reg.register("session.read", lambda host, ctx: (ctx.plugin, host, object()))
    calls = []
    select = reg._select

    def track(surface, declared):
        calls.append((surface, declared))
        return select(surface, declared)

    monkeypatch.setattr(reg, "_select", track)
    pools = [
        reg.build_pool(plugin=name, host=name, surface="ui", declared={"session.read"}) for name in ("left", "right")
    ]
    first, second = pools
    a, b = first["session.read"], second["session.read"]
    assert a[:2] == ("left", "left") and b[:2] == ("right", "right")
    assert a is not b and len(calls) == 1
    monkeypatch.setattr(reg, "resolve_declared", lambda _: set())
    reg.invalidate_declared("left")
    assert not first and second["session.read"] is b
    reg.release_plugin("left")
    assert second["session.read"] is b


@pytest.mark.parametrize("declared", [None, {"process.start"}])
def test_eviction_does_not_detach_retained_grants(monkeypatch, declared):
    reg = CapabilityRegistry()
    monkeypatch.setattr("drifox_zero.capabilities.registry._CACHE_MAX", 2)
    reg.register("process.start", lambda _: lambda: 1)
    pool = reg.build_pool(plugin="probe", host=None, surface="ui", declared=declared)
    old = pool["process.start"]
    for i in range(8):
        reg.build_pool(plugin=f"p-{i}", host=None, surface="ui", declared={f"other.{i}"})
    reg.register("process.start", lambda _: lambda: 2)
    assert pool["process.start"]() == 2
    with pytest.raises(CapabilityDenied, match="提供者已更换"):
        old()
    reg.unregister("process.start")
    assert "process.start" not in pool
    reg.register("process.start", lambda _: lambda: 3)
    assert pool["process.start"]() == 3


def test_unrelated_changes_do_not_refresh_long_lived_pools(monkeypatch):
    reg = CapabilityRegistry()
    pool = reg.build_pool(plugin="probe", host=object(), surface="ui", declared={"session.read"})
    calls = []
    refresh = pool._refresh

    def track(*args):
        calls.append(1)
        refresh(*args)

    monkeypatch.setattr(pool, "_refresh", track)
    for _ in range(5):
        reg.register("session.write", lambda _: "other")
        reg.register("session.read", lambda _: "other", surface="tool")
        assert "session.read" not in pool
    assert not calls
    reg.register("session.read", lambda _: 10)
    assert pool["session.read"] == 10 and calls == [1]
    reg.register("plugin.log", lambda _: "free")
    assert pool["plugin.log"] == "free" and calls == [1, 1]


def test_weak_index_does_not_retain_old_providers():
    reg = CapabilityRegistry()

    def provide(host):
        return host

    reference = ref(provide)
    reg.register("session.read", provide)
    pool = reg.build_pool(plugin="probe", host=None, surface="ui", declared=None)
    reg.unregister("session.read")
    assert not pool
    del provide
    gc.collect()
    assert reference() is None
    reg.release_plugin("probe")
    del pool
    gc.collect()
    assert not reg._live_specs


def test_bootstrap_readiness_is_local_to_registry_and_generation(monkeypatch):
    from drifox_zero.capabilities import bootstrap
    from plugins.conversation_engine.capabilities import tool_core

    monkeypatch.setattr(bootstrap, "_READY", {})
    monkeypatch.setattr(CapabilityRegistry, "_instance", None)
    installs = []

    def install(batch):
        installs.append(1)
        batch.register("session.read", lambda _: "alive", surface="tool")

    monkeypatch.setattr(tool_core, "register", install)
    for reset in (lambda: None, CapabilityRegistry.get_instance().clear, CapabilityRegistry.reset_instance):
        reset()
        bootstrap.ensure_registered("tool")
        bootstrap.ensure_registered("tool")
        reg = CapabilityRegistry.get_instance()
        assert reg.has("session.read", "tool")
    assert len(installs) == 3


def test_registration_cannot_restore_an_empty_registry_after_clear():
    reg = CapabilityRegistry()
    with pytest.raises(RuntimeError, match="清空"):
        with reg.registration_batch() as batch:
            batch.register("session.read", lambda _: "obsolete")
            reg.clear()
    assert not reg.registered()


def test_service_churn_only_refreshes_explicit_consumers(monkeypatch):
    reg = CapabilityRegistry()
    cid = "service.example:label"
    args = dict(surface="tool", host=None)
    legacy = reg.build_pool(**args, plugin="legacy", declared=None)
    reader = reg.build_pool(**args, plugin="client", declared={cid})
    publisher = reg.build_pool(**args, plugin="example", declared={cid})
    monkeypatch.setattr(legacy, "_refresh", lambda *_: pytest.fail("unrelated service disturbed legacy pool"))
    for version in range(3):
        close = publisher.provide(cid, lambda v=version: v)
        assert reader[cid]() == version and cid not in legacy
        assert reg.build_pool(**args, plugin="legacy", declared=None) is legacy
        close()
        assert cid not in reader and cid not in legacy
