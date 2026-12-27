"""依赖分支的权限和寿命以每次 setup 为界。"""

import pytest

from drifox_zero.capabilities.injection import defer_injections
from drifox_zero.capabilities.pool import CapabilityDenied
from drifox_zero.capabilities.registry import CapabilityRegistry

READ = "service.backend:read"
WRITE = "service.backend:write"
META = "service.backend:meta"


@pytest.fixture
def pools():
    reg = CapabilityRegistry()
    args = dict(surface="tool", host=None, declared=[READ, WRITE, META])
    try:
        yield reg.build_pool(plugin="backend", **args), reg.build_pool(plugin="client", **args)
    finally:
        reg.clear()


def test_branch_cannot_expand_or_outlive_one_setup(pools):
    publisher, client = pools
    group = publisher.provide_many({READ: lambda: 1, WRITE: lambda: 2})
    rounds, disposed = [], []

    def setup(ready):
        ready[WRITE] = client[WRITE]
        with pytest.raises(CapabilityDenied, match="子视图"):
            ready.branch(WRITE)
        with pytest.raises(CapabilityDenied):
            ready.branch(META)
        child = ready.branch(READ)
        n = child[READ]()
        child.on_dispose(lambda: disposed.append(n))
        rounds.append((ready, child, child[READ]))

    stop = client.inject(READ, setup, optional=META)
    ready, first, saved = rounds[0]
    with pytest.raises(RuntimeError, match="setup"):
        ready.branch(READ)
    group.replace({READ: lambda: 3, WRITE: lambda: 4})
    assert disposed == [1] and first.status(READ) == "disposed"
    with pytest.raises(CapabilityDenied):
        saved()
    assert rounds[-1][2]() == 3
    stop()
    stop()
    assert disposed == [1, 3] and client[READ]() == 3


def test_branch_rollback_and_delayed_change_of_sibling(pools):
    publisher, client = pools
    publisher.provide(READ, lambda: 1)
    withdraw = publisher.provide(META, lambda: 2)
    released = []

    def start(ready):
        ready.branch(READ).on_dispose(lambda: released.append(1))
        with defer_injections():
            withdraw()
            with pytest.raises(CapabilityDenied, match="更换"):
                ready.branch(READ)
        raise ValueError("setup failed")

    with pytest.raises(ValueError, match="setup failed"):
        client.inject([READ, META], start)
    assert released == [1]
    assert client[READ]() == 1
