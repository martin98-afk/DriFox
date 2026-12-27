"""服务换代的外部观察边界，覆盖工具试载与独立目录事务。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack

import pytest

from drifox_zero.capabilities.pool import CapabilityDenied
from drifox_zero.capabilities.registry import CapabilityRegistry

READ = "service.store:read"
WRITE = "service.store:write"


@pytest.fixture
def reg():
    registry = CapabilityRegistry()
    yield registry
    registry.clear()


def view(reg, name="store"):
    return reg.build_pool(plugin=name, host=None, surface="tool", declared={READ, WRITE})


def test_trial_publishes_all_direct_services_once_and_drops_removed_ids(reg):
    client = view(reg, "client")
    seen = []

    def observe(ready):
        assert not reg._lock._is_owned()
        seen.append(tuple(action() for action in ready.values()))

    client.inject([], observe, optional=[READ, WRITE])
    for version in (1, 2, 3):
        with ExitStack() as cleanup, reg.stage_reload("store", cleanup, surface="tool") as publish:
            candidate = view(reg)
            candidate.branch(READ).provide(READ, lambda value=version: value)
            if version < 3:
                candidate.provide(WRITE, lambda value=version: value)
            with publish():
                assert len(seen) == version
        assert client[READ]() == version
    assert seen == [(), (1, 1), (2, 2), (3,)]
    assert WRITE not in client


def test_failed_component_commit_keeps_previous_actions_and_consumers(reg):
    source, client = view(reg), view(reg, "client")
    source.provide(READ, lambda: 1)
    saved = client[READ]
    seen = []
    client.inject(READ, lambda ready: seen.append(ready[READ]()))
    with pytest.raises(ValueError), ExitStack() as cleanup, reg.stage_reload("store", cleanup, surface="tool") as publish:
        view(reg).provide(READ, lambda: 2)
        with publish():
            raise ValueError("tool table rejected")
    assert saved() == 1 and seen == [1]


def test_superseded_trial_cannot_overwrite_newer_publication(reg):
    source, client = view(reg), view(reg, "client")
    source.provide(READ, lambda: 1)
    old = client[READ]

    def replace():
        with ExitStack() as cleanup, reg.stage_reload("store", cleanup, surface="tool") as publish:
            view(reg).provide(READ, lambda: 3)
            with publish():
                pass

    with ExitStack() as cleanup, reg.stage_reload("store", cleanup, surface="tool") as publish:
        view(reg).provide(READ, lambda: 2)
        with ThreadPoolExecutor(1) as executor:
            executor.submit(replace).result(timeout=3)
        with pytest.raises(RuntimeError, match="试载已失效"), publish():
            pytest.fail("过期试载不能修改工具表")
    with pytest.raises(CapabilityDenied):
        old()
    assert client[READ]() == 3


def test_conflicting_publisher_is_rejected_before_switching_tools(reg):
    reg.register(READ, lambda _: lambda: 7, owner="host", surface="tool")
    with ExitStack() as cleanup, reg.stage_reload("store", cleanup, surface="tool") as publish:
        view(reg).provide(READ, lambda: 2)
        with pytest.raises(RuntimeError, match="占用"), publish():
            pytest.fail("服务冲突不能修改工具表")
    assert view(reg, "client")[READ]() == 7


@pytest.mark.parametrize("event", ["unload", "close", "conflict"])
def test_synchronous_reentry_during_commit_cannot_resurrect_stale_service(reg, event):
    with ExitStack() as cleanup, reg.stage_reload("store", cleanup, surface="tool") as publish:
        branch = view(reg).branch(READ)
        branch.provide(READ, lambda: "stale")
        with pytest.raises(RuntimeError, match="失效"), publish():
            if event == "unload":
                reg.release_plugin("store")
            elif event == "close":
                branch.close()
            else:
                reg.register(READ, lambda _: lambda: "current", owner="host", surface="tool")
    if event == "conflict":
        assert view(reg, "client")[READ]() == "current"
    else:
        assert not reg.has(READ, "tool")
