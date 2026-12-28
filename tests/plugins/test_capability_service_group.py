"""同一组服务随实现一起切换。旧引用、旧句柄和其它作用域都不能复活它。"""

import asyncio
from contextlib import ExitStack

import pytest

from drifox_zero.capabilities.pool import CapabilityDenied
from drifox_zero.capabilities.registry import CapabilityRegistry

READ = "service.store:read"
WRITE = "service.store:write"


@pytest.fixture
def registry():
    reg = CapabilityRegistry()
    yield reg
    reg.clear()


def pool(reg, name="store"):
    return reg.build_pool(plugin=name, host=None, surface="tool", declared={READ, WRITE})


def test_group_replacement_is_single_step_and_keeps_old_version_on_error(registry):
    source, client = pool(registry), pool(registry, "reader")
    seen = []
    client.inject([], lambda ready: seen.append(tuple(fn() for fn in ready.values())), optional=[READ, WRITE])
    actions = {READ: lambda: 1, WRITE: lambda: 2}
    group = source.provide_many(actions)
    actions.clear()
    saved = client[READ]
    with pytest.raises(ValueError):
        group.replace({READ: lambda: 3})
    with pytest.raises(TypeError):
        group.replace({READ: lambda: 3, WRITE: None})
    assert saved() == 1 and seen == [(), (1, 2)]
    group.replace({READ: lambda: 3, WRITE: lambda: 4})
    assert seen == [(), (1, 2), (3, 4)]
    with pytest.raises(CapabilityDenied):
        saved()
    group()
    group()
    assert seen == [(), (1, 2), (3, 4), ()]
    source.provide(READ, lambda: 5)
    with pytest.raises(PermissionError):
        group.replace({READ: lambda: 6, WRITE: lambda: 7})
    assert client[READ]() == 5


def test_group_cannot_expand_authority_or_resume_after_regrant(registry, monkeypatch):
    source = pool(registry)
    with pytest.raises(ValueError):
        source.provide_many({})
    with pytest.raises(PermissionError):
        source.provide_many({READ: lambda: 1, "service.other:read": lambda: 2})
    with pytest.raises(PermissionError):
        source.restrict(READ).provide_many({READ: lambda: 1, WRITE: lambda: 2})
    assert not registry.registered()
    actions = {READ: lambda: 1, WRITE: lambda: 2}
    group = source.provide_many(actions)
    monkeypatch.setattr(registry, "resolve_declared", lambda _: {READ})
    registry.invalidate_declared("store")
    monkeypatch.setattr(registry, "resolve_declared", lambda _: {READ, WRITE})
    registry.invalidate_declared("store")
    with pytest.raises(PermissionError):
        group.replace(actions)
    assert not registry.registered()


def test_trial_and_delayed_async_call_follow_generation(registry):
    async def read():
        return 1

    with ExitStack() as cleanup, registry.stage_reload("store", cleanup, surface="tool") as publish:
        group = pool(registry).provide_many({READ: read})
        assert not registry.registered()
        with publish():
            pass
    client = pool(registry, "client")
    pending = client[READ]()
    group.replace({READ: lambda: 2})
    with pytest.raises(CapabilityDenied):
        asyncio.run(pending)
    assert client[READ]() == 2
    registry.release_plugin("store")
    with pytest.raises(PermissionError):
        group.replace({READ: read})


def test_retirement_withdraws_all_publications_before_deferred_cleanup(registry):
    source, client = pool(registry), pool(registry, "reader")
    source.provide(READ, lambda: 1)
    source.branch(WRITE).provide(WRITE, lambda: 2)
    seen = []
    client.inject([], lambda ready: seen.append(tuple(ready)), optional=[READ, WRITE])
    with ExitStack() as cleanup:
        registry.release_plugin("store", surface="tool", cleanup=cleanup)
        assert not {READ, WRITE}.intersection(client)
        assert seen == [(READ, WRITE)]
    assert seen == [(READ, WRITE), ()]


def test_reentrant_replace_does_not_overwrite_newer_publication(registry):
    source, client = pool(registry), pool(registry, "reader")
    group = source.provide_many({READ: lambda: 1})

    class Reentrant(dict):
        def keys(self):
            group.replace({READ: lambda: 2})
            return super().keys()

        def __iter__(self):
            return super().__iter__()

    with pytest.raises(PermissionError):
        group.replace(Reentrant({READ: lambda: 3}))
    assert client[READ]() == 2


def test_replace_before_commit_and_after_rollback_cannot_touch_old_service(registry):
    active = pool(registry).provide_many({READ: lambda: 1})
    client = pool(registry, "reader")
    with ExitStack() as cleanup, registry.stage_reload("store", cleanup, surface="tool"):
        trial = pool(registry).provide_many({READ: lambda: 2})
        with pytest.raises(PermissionError):
            trial.replace({READ: lambda: 3})
    with pytest.raises(PermissionError):
        trial.replace({READ: lambda: 4})
    assert client[READ]() == 1
    active.replace({READ: lambda: 5})
    assert client[READ]() == 5


def test_replace_refreshes_only_changed_actions_and_does_not_pin_old_code(registry):
    import gc
    from weakref import ref

    source, client = pool(registry), pool(registry, "reader")
    seen = []

    def read():
        return 1

    def write():
        return 2

    handle = source.provide_many({READ: read, WRITE: write})
    client.inject(READ, lambda ready: seen.append(ready[READ]()))
    old_read, old_write = client[READ], client[WRITE]
    version = registry._entries_version
    handle.replace({WRITE: write, READ: read})
    assert registry._entries_version == version
    handle.replace({READ: read, WRITE: lambda: 3})
    assert client[READ] is old_read and old_read() == 1
    assert seen == [1] and client[WRITE]() == 3
    with pytest.raises(CapabilityDenied):
        old_write()
    reference = ref(write)
    del write
    gc.collect()
    assert reference() is None


def test_replacement_checks_entire_group_even_for_unchanged_actions(registry):
    source, client = pool(registry), pool(registry, "reader")

    def read():
        return 1

    handle = source.provide_many({READ: read, WRITE: lambda: 2})
    registry.register(READ, lambda _: lambda: 4, owner="other", surface="tool")
    with pytest.raises(PermissionError):
        handle.replace({READ: read, WRITE: lambda: 3})
    assert client[WRITE]() == 2 and client[READ]() == 4
    handle()
    assert client[READ]() == 4 and WRITE not in client


def test_inflight_update_cannot_publish_after_plugin_is_reloaded(registry):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    started, resume = Event(), Event()
    handle = pool(registry).provide_many({READ: lambda: 1})

    class PausedUpdate(dict):
        def keys(self):
            started.set()
            assert resume.wait(3)
            return super().keys()

        def __iter__(self):
            return super().__iter__()

    with ThreadPoolExecutor(1) as executor:
        pending = executor.submit(handle.replace, PausedUpdate({READ: lambda: 2}))
        try:
            assert started.wait(3)
            with ExitStack() as cleanup, registry.stage_reload("store", cleanup, surface="tool") as publish:
                pool(registry).provide_many({READ: lambda: 3})
                with publish():
                    pass
        finally:
            resume.set()
        with pytest.raises(PermissionError):
            pending.result(timeout=3)
    handle()
    assert pool(registry, "reader")[READ]() == 3


def test_group_revalidates_once_per_phase_and_rejects_reentrant_revocation(registry, monkeypatch):
    from drifox_zero.capabilities.services import _Publication

    original = _Publication._live
    checks = []

    def count(owner):
        checks.append(owner.plugin)
        return original(owner)

    actions = {f"service.store:item{i}": lambda: 1 for i in range(128)}
    with ExitStack() as cleanup, registry.stage_reload("store", cleanup, surface="tool") as publish:
        candidate = registry.build_pool(surface="tool", plugin="store", host=None, declared=actions.keys())
        candidate.provide_many(actions)
        candidate._scope.restrict(frozenset(actions))
        monkeypatch.setattr(_Publication, "_live", count)
        with pytest.raises(RuntimeError, match="已失效"), publish():
            assert checks == ["store"]
            candidate._scope.restrict(frozenset(actions) - {"service.store:item127"})
        assert checks == ["store", "store"]
    assert not registry.registered()
