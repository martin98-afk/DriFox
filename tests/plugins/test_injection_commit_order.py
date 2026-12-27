"""注册表已换代、通知仍在排队时，旧依赖不能向下游发布过期结果。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack

import pytest

from drifox_zero.capabilities.registry import CapabilityRegistry

OUT = "service.adapter:current"


@pytest.fixture
def reg():
    registry = CapabilityRegistry()
    yield registry
    registry.clear()


def view(reg, name, *ids):
    return reg.build_pool(plugin=name, host=None, surface="tool", declared=ids)


@pytest.mark.parametrize("optional", [False, True])
@pytest.mark.parametrize("during", ["setup", "validation"])
def test_delayed_notice_cannot_expose_stale_derived_service(reg, optional, during):
    source = "session.read"
    reg.register(source, lambda _: 1, surface="tool")
    adapter = view(reg, "adapter", source, "session.write", OUT)
    events = []
    view(reg, "consumer", OUT).inject(OUT, lambda ready: events.append(ready[OUT]()))
    stops = []

    with ExitStack() as notices:

        def change():
            with reg.registration_batch(cleanup=notices) as updates:
                updates.register("session.write" if optional else source, lambda _: 2, surface="tool")

        def setup(ready):
            value = ready.get("session.write", ready[source])

            class Action:
                def __call__(self):
                    return value

            if value == 1 and during == "setup":
                change()
            if value == 1 and during == "validation":
                # 检查可调用对象也可能重入宿主。
                class Meta(type):
                    def __getattribute__(cls, name):
                        if name == "__call__":
                            change()
                        return super().__getattribute__(name)

                class Deferred(Action, metaclass=Meta):
                    pass

                ready.provide(OUT, Deferred())
            else:
                ready.provide(OUT, Action())
            return lambda: stops.append(value)

        stop = adapter.inject(source, setup, optional=["session.write"] if optional else [])
    assert events == [2]
    assert stops == [1]
    stop()
    assert stops == [1, 2]


@pytest.mark.parametrize("raises", [False, True])
def test_main_dispatch_failure_does_not_wedge_injection(reg, raises):
    cid = "session.read"
    calls = []
    handle = view(reg, "client", cid).inject(cid, lambda ready: calls.append(ready[cid]))
    effect = next(iter(reg._effects[cid, "tool"]))

    def reject(callback):
        if raises:
            raise RuntimeError("private dispatcher failure")
        return False

    effect._post = reject
    with ThreadPoolExecutor(1) as worker:
        worker.submit(reg.register, cid, lambda _: 1, surface="tool").result(timeout=3)
    snapshot = handle.snapshot()
    assert snapshot["status"] == "failed"
    assert "private" not in repr(snapshot) and not calls
    assert handle.retry() and not handle.retry()
    reg.register(cid, lambda _: 2, surface="tool")
    assert calls == [1, 2]


def test_optional_arrival_invalidates_retained_fallback_before_dispatch(reg):
    source = "session.read"
    adapter = view(reg, "adapter", source, OUT)
    client = view(reg, "consumer", OUT)
    seen = []

    def setup(ready):
        version = ready.get(source, 0)
        ready.provide(OUT, lambda: version)

    adapter.inject([], setup, optional=source)
    client.inject(OUT, lambda ready: seen.append(ready[OUT]()))
    old = client[OUT]
    assert old() == 0
    with ExitStack() as notices:
        with reg.registration_batch(cleanup=notices) as updates:
            updates.register(source, lambda _: 1, surface="tool")
        with pytest.raises(PermissionError):
            old()
        assert seen == [0]
    assert seen == [0, 1] and client[OUT]() == 1


def test_callable_metadata_may_reenter_registry_before_pool_commit(reg):
    cid = "session.read"
    reader = view(reg, "consumer", cid)
    held = []

    class Action:
        def __getattribute__(self, attr):
            if attr == "__name__":
                held.append(reg._lock._is_owned())
                reg.register(cid, lambda _: "updated", surface="tool")
            return object.__getattribute__(self, attr)

        async def __call__(self):
            return "retired"

    reg.register(cid, lambda _: Action(), surface="tool")
    with pytest.raises(PermissionError):
        reader[cid]
    assert held and not any(held)
    assert reader[cid] == "updated"


def test_sync_action_object_in_command_map_cannot_outlive_consumer(reg):
    cid = "plugin.control"

    class Action:
        def __call__(self):
            return 42

    action = Action()
    reg.register(cid, lambda _: lambda: {"run": action, "type": Action}, surface="ui")
    api = reg.build_pool(plugin="demo", host=None, surface="ui", declared={cid})[cid]()
    assert api["type"] is Action and api["run"]() == 42
    reg.release_plugin("demo")
    with pytest.raises(PermissionError):
        api["run"]()
    assert action() == 42


async def test_sync_export_returning_coroutine_rechecks_optional_on_first_await(reg):
    source = "session.read"
    adapter = view(reg, "adapter", source, OUT)
    client = view(reg, "consumer", OUT)
    calls = []

    def setup(ready):
        version = ready.get(source, 0)

        async def run():
            calls.append(version)
            return version

        ready.provide(OUT, lambda: run())

    adapter.inject([], setup, optional=source)
    pending = client[OUT]()
    with ExitStack() as notices:
        with reg.registration_batch(cleanup=notices) as updates:
            updates.register(source, lambda _: 1, surface="tool")
        with pytest.raises(PermissionError):
            await pending
    assert await client[OUT]() == 1
    assert calls == [1]
