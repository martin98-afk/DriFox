"""插件按精确声明共享可调用服务，热更新时不得泄漏旧实现或候选实现。"""

import asyncio
import gc
from contextlib import ExitStack
from weakref import ref

import pytest

from drifox_zero.capabilities import catalog
from plugins.extension_host.capabilities.permission_review import review_manifest_permissions
from drifox_zero.capabilities.pool import CapabilityDenied
from drifox_zero.capabilities.registry import CapabilityRegistry

READ = "service.data-store:read"
FORMAT = "service.renderer:format"
LABEL = "service.renderer:label"


@pytest.fixture
def reg():
    registry = CapabilityRegistry()
    yield registry
    registry.clear()


def view(reg, plugin, *ids, surface="tool"):
    return reg.build_pool(plugin=plugin, surface=surface, host=None, declared=ids)


def test_service_declarations_are_exact_reviewable_and_restricted(reg):
    invalid = ["service.*", "service.data-store:*", "service.:read", "service.other:../read"]
    assert catalog.unknown_declared([READ, *invalid]) == invalid
    review = review_manifest_permissions({"capabilities": [READ]})
    assert [item["id"] for item in review["high_risk"]] == [READ]
    assert not review["unknown"]
    data = view(reg, "data-store", READ, FORMAT, "session.read")
    for cid in (FORMAT, "session.read"):
        with pytest.raises(PermissionError):
            data.provide(cid, lambda: 0)
    with pytest.raises(CapabilityDenied):
        data.restrict().provide(READ, lambda: 0)
    with pytest.raises(TypeError):
        data.provide(READ, object())
    with pytest.raises(CapabilityDenied):
        view(reg, "data-store").provide(READ, lambda: 0)
    legacy = reg.build_pool(plugin="old", host=None, surface="tool", declared=None)
    data.provide(READ, lambda: "ok")
    for hidden in [legacy, view(reg, "wild", *catalog.expand(["*"])), view(reg, "missing")]:
        assert READ not in hidden and hidden.status(READ) == "undeclared"
        with pytest.raises(CapabilityDenied):
            hidden.restrict(READ)
    with pytest.raises(RuntimeError, match="已注册"):
        data.provide(READ, lambda: "broken")
    pool = view(reg, "consumer", READ)
    assert pool.group("service")[READ]() == "ok"
    assert view(reg, "consumer", READ, surface="ui").status(READ) == "unavailable"


def test_reactive_chain_publishes_together_and_stops_downstream_first(reg):
    events = []
    data = view(reg, "data-store", READ)
    renderer = view(reg, "renderer", READ, FORMAT, LABEL)
    client = view(reg, "client", FORMAT, LABEL)

    def convert(ready):
        read = ready[READ]
        events.append("render")
        ready.provide(FORMAT, lambda: read().upper())
        ready.provide(LABEL, lambda: "!")
        return lambda: events.append("-render")

    def display(ready):
        events.append(ready[FORMAT]() + ready[LABEL]())
        return lambda: events.append("-display")

    client.inject(FORMAT, display, optional=[LABEL])
    renderer.inject(READ, convert)
    assert not events
    remove = data.provide(READ, lambda: "first")
    saved = client[FORMAT]
    assert events == ["render", "FIRST!"]
    remove()
    remove()
    assert events == ["render", "FIRST!", "-display", "-render"]
    data.provide(READ, lambda: "second")
    remove()
    with pytest.raises(CapabilityDenied):
        saved()
    assert client[FORMAT]() == "SECOND"
    reg.release_plugin("renderer")
    reg.release_plugin("client")
    assert events[4:] == ["render", "SECOND!", "-display", "-render"]
    assert reg.registered() == [READ] and not reg._effects


def test_failed_setup_never_exposes_partial_services(reg):
    data = view(reg, "data-store", READ)
    data.provide(READ, lambda: 0)
    renderer = view(reg, "renderer", READ, FORMAT, LABEL)
    client = view(reg, "client", FORMAT, LABEL)
    calls = []
    client.inject(FORMAT, calls.append)

    def broken(ready):
        ready.provide(FORMAT, lambda: 1)
        raise ValueError("not ready")

    with pytest.raises(ValueError, match="not ready"):
        renderer.inject(READ, broken)
    renderer.provide(LABEL, lambda: 2)

    def conflict(ready):
        ready.provide(FORMAT, lambda: 1)
        ready.provide(LABEL, lambda: 3)

    with pytest.raises(RuntimeError, match="已注册"):
        renderer.inject(READ, conflict)
    assert calls == [] and FORMAT not in client and client[LABEL]() == 2


@pytest.mark.parametrize("target", ["data-store", "client"])
def test_revoked_service_never_resurrects_retained_handle(reg, monkeypatch, target):
    data = view(reg, "data-store", READ)
    client = view(reg, "client", READ)
    policy = {READ}
    monkeypatch.setattr(reg, "resolve_declared", lambda _: policy)
    calls = []

    async def read():
        calls.append("called")
        return 1

    data.provide(READ, read)
    saved = client[READ]
    waiting = saved()
    policy.clear()
    reg.invalidate_declared(target)
    policy.add(READ)
    reg.invalidate_declared(target)
    with pytest.raises(CapabilityDenied):
        asyncio.run(waiting)
    assert READ not in client and not calls
    if target == "data-store":
        assert not reg.has(READ, "tool")
        view(reg, target, READ).provide(READ, read)
    with pytest.raises(CapabilityDenied):
        asyncio.run(saved())
    assert asyncio.run(view(reg, "client", READ)[READ]()) == 1


def test_stale_consumers_do_not_pin_released_service_implementation(reg):
    def handler():
        return 1

    reference = ref(handler)
    data = view(reg, "data-store", READ)
    data.provide(READ, handler)
    saved = view(reg, "client", READ)[READ]
    del handler
    with ExitStack() as cleanup:
        reg.release_plugin("data-store", cleanup=cleanup)
        with pytest.raises(CapabilityDenied):
            saved()
    gc.collect()
    assert reference() is None


def test_trial_and_reentrant_unload_do_not_leak_publications(reg):
    data = view(reg, "data-store", READ)
    client = view(reg, "client", READ)
    calls = []

    def start(ready):
        n = ready[READ]()
        calls.append(n)
        if n == 3:
            reg.release_plugin("data-store")
        return lambda: calls.append(-n)

    client.inject(READ, start)
    data.provide(READ, lambda: 1)
    for n in (2, 3):
        with ExitStack() as cleanup, reg.stage_reload("data-store", cleanup, surface="tool") as publish:
            candidate = view(reg, "data-store", READ)
            candidate.provide(READ, lambda n=n: n)
            assert calls == [1] and client[READ]() == 1
            if n == 3:
                with publish():
                    pass
    assert calls == [1, -1, 3, -3]
    assert READ not in client


def test_binding_handle_diagnoses_failure_and_retries_only_the_failed_feature(reg):
    data = view(reg, "data-store", READ)
    client = view(reg, "client", READ)
    events = []

    def start(ready):
        events.append(ready[READ]())
        if len(events) == 1:
            raise ValueError("private message")
        return lambda: events.append("stop")

    handle = client.inject(READ, start)
    assert handle.snapshot()["status"] == "waiting"
    assert handle.snapshot()["missing"] == [READ] and not handle.retry()
    other = []
    client.inject(READ, lambda ready: other.append(ready[READ]()))
    withdraw = data.provide(READ, lambda: "ok")
    failed = handle.snapshot()
    assert failed["status"] == "failed" and failed["error_type"] == "ValueError"
    assert "private message" not in repr(failed)
    assert handle.retry() and not handle.retry()
    assert events == ["ok", "ok"] and other == ["ok"]
    assert handle.snapshot()["status"] == "active" and not handle.snapshot()["error_type"]
    withdraw()
    assert handle.snapshot()["status"] == "waiting"
    assert events[-1] == "stop"
    handle()
    handle()
    assert handle.snapshot()["status"] == "disposed" and not handle.retry()


def test_deferred_start_failure_is_recoverable_without_reloading_plugin(reg):
    data = view(reg, "data-store", READ)
    data.provide(READ, lambda: "ok")
    seen = []

    def setup(ready):
        seen.append(ready[READ]())
        if len(seen) == 1:
            raise RuntimeError("try again")

    with ExitStack() as cleanup, reg.stage_reload("client", cleanup, surface="tool") as publish:
        handle = view(reg, "client", READ).inject(READ, setup)
        assert handle.snapshot()["status"] == "pending" and not handle.retry()
        with publish():
            pass
    assert handle.snapshot()["status"] == "failed"
    assert handle.retry() and handle.snapshot()["status"] == "active"
    assert seen == ["ok", "ok"]
    reg.release_plugin("client")
    assert handle.snapshot()["status"] == "disposed" and not reg._effects


def test_reverting_to_legacy_manifest_drops_explicit_access(reg, monkeypatch):
    legacy = reg.build_pool(plugin="old", host=None, surface="tool", declared=None)
    data = view(reg, "data-store", READ)
    data.provide(READ, lambda: "ok")
    client = view(reg, "client", READ)
    saved = client[READ]
    monkeypatch.setattr(reg, "resolve_declared", lambda name: {READ} if name == "old" else None)
    reg.invalidate_declared("old")
    assert legacy.status(READ) == "undeclared"
    reg.invalidate_declared("client")
    assert client.status(READ) == "undeclared"
    with pytest.raises(CapabilityDenied):
        saved()
    reg.invalidate_declared("data-store")
    assert not reg.has(READ, "tool")


def test_reverse_index_releases_unused_ids_after_eviction_and_clear(reg, monkeypatch):
    monkeypatch.setattr("drifox_zero.capabilities.registry._CACHE_MAX", 8)
    data = view(reg, "data-store", READ)
    reader = view(reg, "client", READ)
    for i in range(300):
        view(reg, "client", f"service.peer-{i}:read")
    gc.collect()
    assert len(reg._service_users) <= 9
    stop = data.provide(READ, lambda: 1)
    assert reader[READ]() == 1
    stop()
    assert READ not in reader
    reg.clear()
    del data, reader, stop
    gc.collect()
    assert not reg._service_users


def test_long_chain_starts_and_drains_without_python_recursion(reg):
    length = 320
    events = []

    def key(n):
        return f"service.stage-{n}:read"

    def stage(n):
        def start(ready):
            value = ready[key(n - 1)]() + 1
            ready.provide(key(n), lambda: value)
            events.append(value)
            return lambda: events.append(-value)

        return start

    for n in range(1, length + 1):
        client = view(reg, f"stage-{n}", key(n - 1), key(n))
        client.inject(key(n - 1), stage(n))
    root = view(reg, "stage-0", key(0))
    for _ in range(2):
        events.clear()
        remove = root.provide(key(0), lambda: 0)
        assert events == list(range(1, length + 1))
        remove()
        assert events[length:] == list(range(-length, 0))
        assert not reg.registered()


def test_feedback_via_two_optional_services_is_bounded(reg):
    # 接收到对方的服务就撤销自己，缺失时又重新发布，构成会振荡的依赖。
    calls = []

    def toggler(source, output, when):
        def setup(ready):
            calls.append(output)
            assert len(calls) < 100
            if (source in ready) == when:
                ready.provide(output, lambda: 1)

        return setup

    data = view(reg, "data-store", READ, FORMAT)
    renderer = view(reg, "renderer", READ, FORMAT)
    reg.register("session.read", lambda _: "alive", surface="tool")
    left = data.inject([], toggler(FORMAT, READ, False), optional=[FORMAT])
    right = renderer.inject([], toggler(READ, FORMAT, True), optional=[READ])
    assert "disposed" in {left.snapshot()["status"], right.snapshot()["status"]}
    assert len(calls) < 100
    left()
    right()
    assert not reg._effects and reg.registered() == ["session.read"]


def test_dependency_snapshot_is_filtered_detached_and_follows_control_grant(reg):
    from plugins.foundation.capabilities.ui_core import _plugin_control

    reg.register("plugin.control", _plugin_control)
    control = view(reg, "inspector", "plugin.control", surface="ui")["plugin.control"]()
    inspect_graph = control["dependencies"]
    client = view(reg, "client", READ)
    handle = client.inject(READ, lambda ready: None)
    report = inspect_graph("client")
    assert report == {"services": [], "bindings": [handle.snapshot()]}
    report["bindings"][0]["required"].clear()
    assert inspect_graph()["bindings"][0]["required"] == [READ]
    with ExitStack() as cleanup, reg.stage_reload("data-store", cleanup, surface="tool") as publish:
        data = view(reg, "data-store", READ)
        data.provide(READ, lambda: pytest.fail("diagnostics invoked the provider"))
        assert not inspect_graph()["services"]
        with publish():
            pass
    assert inspect_graph("data-store") == {
        "services": [{"plugin": "data-store", "surface": "tool", "id": READ}],
        "bindings": [],
    }
    assert inspect_graph()["bindings"][0]["status"] == "active"
    reg.release_plugin("client")
    reg.release_plugin("data-store")
    assert inspect_graph() == {"services": [], "bindings": []}
    reg.release_plugin("inspector")
    with pytest.raises(CapabilityDenied):
        inspect_graph()


def test_wide_fan_in_waits_for_all_and_is_not_mistaken_for_feedback(reg):
    names = [f"service.worker-{i}:run" for i in range(32)]
    events = []
    aggregate = view(reg, "client", *names)
    handle = aggregate.inject(names, lambda ready: events.append(len(ready)) or (lambda: events.append(0)))
    for i, cid in enumerate(names):
        worker = view(reg, f"worker-{i}", READ, cid)
        worker.inject(READ, lambda ready, key=cid: ready.provide(key, ready[READ]))
    data = view(reg, "data-store", READ)
    for _ in range(2):
        stop = data.provide(READ, lambda: "ok")
        assert handle.snapshot()["status"] == "active"
        stop()
        assert handle.snapshot()["status"] == "waiting"
    assert events == [len(names), 0, len(names), 0]


def test_duplicate_in_trial_is_rejected_before_commit_and_withdraw_frees_the_name(reg):
    data = view(reg, "data-store", READ)
    data.provide(READ, lambda: "old")
    with ExitStack() as cleanup, reg.stage_reload("data-store", cleanup, surface="tool"):
        pool = view(reg, "data-store", READ)
        remove = pool.provide(READ, lambda: "candidate")
        with pytest.raises(RuntimeError, match="已注册"):
            pool.provide(READ, lambda: "duplicate")
        child = pool.branch(READ)
        with pytest.raises(RuntimeError, match="已注册"):
            child.provide(READ, lambda: "duplicate in branch")
        remove()
        child.provide(READ, lambda: "branch")
        child.close()
        pool.provide(READ, lambda: "valid")
    assert data[READ]() == "old"


def test_async_service_object_checks_again_when_await_starts(reg):
    class Service:
        async def __call__(self):
            return "old"

    data = view(reg, "data-store", READ)
    client = view(reg, "client", READ)
    remove = data.provide(READ, Service())
    pending = client[READ]()
    remove()
    with pytest.raises(CapabilityDenied):
        asyncio.run(pending)


@pytest.mark.parametrize("required", [False, True])
def test_derived_siblings_rebind_once_after_cleanup_and_never_see_partial_versions(reg, required):
    outputs = [f"service.worker-{i}:run" for i in range(32)]
    events = []
    data = view(reg, "data-store", READ)
    group = data.provide_many({READ: lambda: 1})

    def convert(ready, key):
        ready.provide(key, ready[READ])
        return lambda: events.append("worker closed")

    for i, cid in enumerate(outputs):
        view(reg, f"worker-{i}", READ, cid).inject(READ, lambda ready, key=cid: convert(ready, key))

    def aggregate(ready):
        events.append(tuple(fn() for fn in ready.values()))
        ready.provide(FORMAT, lambda: len(ready))
        return lambda: events.append("aggregate closed")

    renderer = view(reg, "renderer", FORMAT, *outputs)
    renderer.inject(outputs if required else [], aggregate, optional=outputs)
    client = view(reg, "client", FORMAT)
    client.inject(FORMAT, lambda ready: events.append(ready[FORMAT]()) or (lambda: events.append("client closed")))
    old = client[FORMAT]
    assert events == [(1,) * len(outputs), len(outputs)]
    events.clear()
    group.replace({READ: lambda: 2})
    closed = ["client closed", "aggregate closed"] + ["worker closed"] * len(outputs)
    assert events == closed + [(2,) * len(outputs), len(outputs)]
    with pytest.raises(CapabilityDenied):
        old()
    events.clear()
    group()
    assert events == closed + ([] if required else [(), 0])


@pytest.mark.parametrize("client_first", [False, True])
def test_host_batch_and_direct_source_share_the_same_final_bindings(reg, client_first):
    source = "session.read"
    outputs = [f"service.worker-{i}:run" for i in range(4)]
    client = view(reg, "client", source, *outputs)
    seen = []

    def watch(ready):
        seen.append((ready[source], len(ready)))
        assert all(ready[cid]() == ready[source] for cid in outputs if cid in ready)

    if client_first:
        client.inject(source, watch, optional=outputs)
    for i, cid in enumerate(outputs):
        worker = view(reg, f"worker-{i}", source, cid)
        worker.inject(source, lambda ready, key=cid: ready.provide(key, lambda: ready[source]))
    if not client_first:
        client.inject(source, watch, optional=outputs)
    reg.register(source, lambda _: 1, surface="tool")
    with reg.registration_batch() as batch:
        batch.register(source, lambda _: 2, surface="tool")
    reg.unregister(source)
    assert seen == [(1, 5), (2, 5)]


def test_revoking_multiple_grants_does_not_wait_for_deferred_setups(reg, monkeypatch):
    from drifox_zero.capabilities.injection import defer_injections

    data = view(reg, "data-store", READ)
    data.provide(READ, lambda: "current")
    calls = []
    client = view(reg, "client", READ)
    for i in range(2):
        client.inject(READ, lambda ready, i=i: lambda: calls.append(i))
    monkeypatch.setattr(reg, "resolve_declared", lambda _: frozenset())
    with defer_injections():
        reg.invalidate_declared("client")
        assert calls == [0, 1]
    assert calls == [0, 1]
