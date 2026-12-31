"""真实资源栈按远端绑定作用域释放共享会话，不以能力名称合并租约。"""

from types import SimpleNamespace

import pytest

from drifox_zero.capabilities.registry import CapabilityRegistry
from drifox_zero.capabilities.scope import PluginScope
from plugins.session_backend.core.conversation import detached


@pytest.fixture
def runtime_leases(monkeypatch):
    closed = []
    registry = CapabilityRegistry()

    class Runtime:
        def close(self):
            closed.append(self)

    monkeypatch.setattr(detached, "DetachedRuntime", Runtime)
    monkeypatch.setattr(detached, "dispatch", SimpleNamespace(is_owner_thread=lambda: True))
    monkeypatch.setattr(detached, "_runtimes", {})

    def acquire(capability):
        scope = PluginScope("consumer", "ui")
        scope.resource_identity = ("peer", "consumer", "ui", 1, 2)
        ctx = SimpleNamespace(plugin="consumer", surface="ui", scope=scope, registry=registry)
        runtime = detached.runtime_for(ctx, capability, shared="frontend")
        return scope, runtime

    return acquire, closed


def test_shared_runtime_closes_only_after_last_lease(runtime_leases):
    acquire, closed = runtime_leases
    first, runtime = acquire("session.command")
    second, duplicate = acquire("session.command")
    state, peer = acquire("session.state")
    assert duplicate is peer is runtime
    first.close()
    assert not closed
    state.close()
    assert not closed
    assert detached._runtimes
    second.close()
    second.close()
    assert closed == [runtime]
    assert not detached._runtimes


def test_last_personal_library_lease_revokes_shared_personal_access(runtime_leases):
    acquire, closed = runtime_leases
    command, runtime = acquire("session.command")
    library, first = acquire("session.library")
    duplicate, second = acquire("session.library")
    assert first is second is runtime
    runtime.frontend = SimpleNamespace(personal=True)
    library.close()
    assert not closed
    duplicate.close()
    assert closed == [runtime]
    assert not detached._runtimes
    command.close()
    assert closed == [runtime]
