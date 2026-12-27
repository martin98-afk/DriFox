"""依赖通知延后时，派生服务不得继续暴露上一代的结果。"""

import asyncio
from contextlib import ExitStack

import pytest

from drifox_zero.capabilities.injection import defer_injections
from drifox_zero.capabilities.pool import CapabilityDenied
from drifox_zero.capabilities.registry import CapabilityRegistry

SOURCE = "service.store:read"
DERIVED = "service.view:render"


def pool(reg, plugin, *ids):
    return reg.build_pool(plugin=plugin, surface="tool", host=None, declared=ids)


@pytest.mark.parametrize("mode", ["sync", "async", "wrapper"])
def test_export_checks_source_during_deferred_withdrawal(mode):
    reg = CapabilityRegistry()
    store = pool(reg, "store", SOURCE)
    view = pool(reg, "view", SOURCE, DERIVED)
    consumer = pool(reg, "reader", DERIVED)
    calls = []

    def setup(ready):
        data = ready[SOURCE]()

        def render():
            calls.append(data)
            return data

        async def render_async():
            return render()

        actions = {"async": render_async, "sync": render, "wrapper": lambda: render_async()}
        ready.provide(DERIVED, actions[mode])

    try:
        remove = store.provide(SOURCE, lambda: "old")
        handle = view.inject(SOURCE, setup)
        saved = consumer[DERIVED]
        pending = saved() if mode != "sync" else None
        with defer_injections():
            remove()
            with pytest.raises(CapabilityDenied):
                if pending is None:
                    saved()
                else:
                    asyncio.run(pending)
        assert calls == [] and handle.snapshot()["status"] == "waiting"
        store.provide(SOURCE, lambda: "new")
        current = consumer[DERIVED]()
        assert (asyncio.run(current) if mode != "sync" else current) == "new"
        assert calls == ["new"]
    finally:
        reg.clear()


def test_setup_cannot_borrow_next_generation_during_delayed_notification():
    reg = CapabilityRegistry()
    store = pool(reg, "store", SOURCE)
    view = pool(reg, "view", SOURCE)
    remove = store.provide(SOURCE, lambda: 1)
    events = []

    def setup(ready):
        value = ready[SOURCE]()
        if value == 1:
            with defer_injections():
                remove()
                with pytest.raises(CapabilityDenied):
                    ready.branch(SOURCE)
        else:
            branch = ready.branch(SOURCE)
            events.append(branch)

    try:
        handle = view.inject(SOURCE, setup)
        assert handle.snapshot()["status"] == "waiting"
        stop = store.provide(SOURCE, lambda: 2)
        assert len(events) == 1 and events[0][SOURCE]() == 2
        stop()
        assert events[0].status(SOURCE) == "disposed"
    finally:
        reg.clear()


def test_multi_hop_export_rejects_stale_snapshot_before_notifications():
    reg = CapabilityRegistry()
    final = "service.card:text"
    store = pool(reg, "store", SOURCE)
    view = pool(reg, "view", SOURCE, DERIVED)
    card = pool(reg, "card", DERIVED, final)
    consumer = pool(reg, "reader", final)

    def convert(source, target):
        def setup(ready):
            snapshot = ready[source]()
            ready.provide(target, lambda: snapshot)

        return setup

    try:
        group = store.provide_many({SOURCE: lambda: 1})
        view.inject(SOURCE, convert(SOURCE, DERIVED))
        card.inject(DERIVED, convert(DERIVED, final))
        saved = consumer[final]
        assert saved() == 1
        with defer_injections():
            group.replace({SOURCE: lambda: 2})
            with pytest.raises(CapabilityDenied):
                saved()
        assert consumer[final]() == 2
        with pytest.raises(CapabilityDenied):
            saved()
    finally:
        reg.clear()


def test_transient_optional_change_does_not_leave_phantom_active_binding():
    reg = CapabilityRegistry()
    optional = "session.read"
    view = pool(reg, "view", optional, DERIVED)
    consumer = pool(reg, "reader", DERIVED)
    starts = []
    cleanups = []

    def setup(ready):
        starts.append(ready.get(optional))
        if len(starts) == 1:
            with reg.registration_batch(cleanup=notices) as updates:
                updates.register(optional, lambda _: 1, surface="tool")
        ready.provide(DERIVED, lambda: "fallback")
        return lambda: cleanups.append("closed")

    try:
        with ExitStack() as notices:
            handle = view.inject([], setup, optional=optional)
            assert DERIVED not in consumer
            reg.unregister(optional, surface="tool")
        assert handle.snapshot()["status"] == "active"
        assert consumer[DERIVED]() == "fallback"
        assert starts == [None, None] and cleanups == ["closed"]
    finally:
        reg.clear()
